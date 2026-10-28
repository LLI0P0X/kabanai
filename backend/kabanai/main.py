"""The composition root: app, routers, transports, housekeeping (docs/09 `main.py`).

Nothing here holds a rule — writes go through module services, refusals are raised
by them and rendered once. What belongs to the composition root is the wiring the
design names: the five module REST routers, the event feed and its SSE form (docs/09:
"the event row doubles as the SSE outbox"), the one refusal shape every transport
shares, and the lease housekeeping task (docs/09: an asyncio task on `housekeeping.tick_s`,
no external cron). The static frontend mount is M3 and is not built at M0/M1.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from sse_starlette import EventSourceResponse, ServerSentEvent

from .core.config import resolve_system_settings
from .core.db import readonly, transaction
from .core.errors import Rejected, refusal
from .core.tokens import bearer_presentation
from .events.bus import EventRow, feed, subscribe, unsubscribe
from .modules.actors.router import router as actors_router
from .modules.actors.service import authenticate
from .modules.attempts.router import router as attempts_router
from .modules.attempts.service import expire_leases
from .modules.cards.router import router as cards_router
from .modules.gitops.router import router as gitops_router
from .modules.projects.router import router as projects_router
from .modules.projects.service import project_id

#: A structured refusal rides a status, not just a body: the request was understood
#: and the presented actor is not allowed it (docs/06 names the body, not the code).
REFUSAL_STATUS = 403


def render_refusal(_request: Request, exc: BaseException) -> JSONResponse:
    """One renderer for every REST refusal, so a route cannot soften a check."""

    if not isinstance(exc, Rejected):
        raise exc
    return JSONResponse(refusal(exc), status_code=REFUSAL_STATUS)


async def housekeeping() -> None:
    """Lease sweeps on `housekeeping.tick_s` (docs/09-server-internals).

    `tick_s <= 0` is the documented test hook: sweep once and stop, so a test can
    watch an expired lease without waiting for the real tick.
    """

    tick = resolve_system_settings().housekeeping.tick_s
    while True:
        await asyncio.sleep(max(tick, 0))
        async with transaction() as conn:
            await expire_leases(conn)
        if tick <= 0:
            return


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[Mapping[str, Any]]:
    """Start the housekeeping task; stop it when the server stops.

    The yielded mapping is Starlette's startup state: nothing extra is handed out
    at M0/M1, so it is empty rather than absent (the protocol asks for a mapping).
    """

    task = asyncio.create_task(housekeeping())
    try:
        yield {}
    finally:
        task.cancel()


app = FastAPI(
    title="kabanai",
    description="Board server: REST transports over the same service layer MCP tools use.",
    lifespan=lifespan,
)

app.add_exception_handler(Rejected, render_refusal)

for module_router in (
    projects_router,
    actors_router,
    cards_router,
    attempts_router,
    gitops_router,
):
    app.include_router(module_router)


@app.get("/projects/{ref}/events")
async def event_feed(
    ref: str,
    authorization: str = Header(...),
    after: int = 0,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Audit rows of one project, oldest first, cursor = `events.id` (docs/03 indexes)."""

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate(conn, presentation=bearer_presentation(authorization), project_id=scope)
        rows = await feed(conn, project_id=scope, after=after, limit=limit)
        return [row.model_dump(mode="json") for row in rows]


@app.get("/projects/{ref}/events/stream")
async def event_stream(
    ref: str,
    authorization: str = Header(...),
    after: int = 0,
) -> EventSourceResponse:
    """SSE over the same audit rows: what the client missed, then the live bus."""

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate(conn, presentation=bearer_presentation(authorization), project_id=scope)
        # Subscribe before the backlog read: a row published in the interval lands in
        # both halves, and the cursor below drops the duplicate rather than losing it.
        queue = subscribe(scope)
        backlog = await feed(conn, project_id=scope, after=after)
    return EventSourceResponse(_outbox(queue, backlog, after))


def _sse(row: EventRow) -> ServerSentEvent:
    """One row per SSE frame; `json.dumps` keeps the payload single-line (the format)."""

    return ServerSentEvent(
        data=json.dumps(row.model_dump(mode="json"), separators=(",", ":")),
        id=str(row.id),
    )


async def _outbox(
    queue: asyncio.Queue[EventRow],
    backlog: list[EventRow],
    cursor: int,
) -> AsyncGenerator[ServerSentEvent]:
    """Backlog, then every bus row after it; the subscription dies with the stream."""

    try:
        last = cursor
        for row in backlog:
            last = max(last, row.id)
            yield _sse(row)
        while True:
            row = await queue.get()
            if row.id <= last:
                continue
            last = row.id
            yield _sse(row)
    finally:
        unsubscribe(queue)
