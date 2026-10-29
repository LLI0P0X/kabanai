"""The composition root: app, routers, transports, housekeeping (docs/09 `main.py`).

Nothing here holds a rule — writes go through module services, refusals are raised
by them and rendered once. What belongs to the composition root is the wiring the
design names: the five module REST routers, the event feed and its SSE form (docs/09:
"the event row doubles as the SSE outbox"), the one refusal shape every transport
shares, the lease housekeeping task (docs/09: an asyncio task on `housekeeping.tick_s`,
no external cron), and the MCP door's mount.

The app is a **factory**, not a module-level object, because docs/09 says one MCP
door per server instance and the SDK's session-manager `run()` is one-shot per door:
a module-level app would hand the same door to uvicorn and to every test. `create_app()`
builds an app and its door together and returns both; the module-level `app` is one
instance per import, which is what uvicorn (`kabanai.main:app`) wants, and a test that
needs its own server calls `create_app()` again.

The static frontend mount is M3 and is not built at M0/M1.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from sse_starlette import EventSourceResponse, ServerSentEvent

from .core.config import resolve_system_settings
from .core.db import readonly, transaction
from .core.errors import Rejected, refusal
from .core.tokens import bearer_presentation
from .events.bus import EventRow, feed, subscribe, unsubscribe
from .mcp import Door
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


#: The event feed and its SSE form belong to the composition root, not to a module
#: service (docs/09: "the event row doubles as the SSE outbox"), so they ride a router
#: of their own that every instance `create_app()` builds includes.
feed_router = APIRouter(tags=["events"])


@feed_router.get("/projects/{ref}/events")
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


@feed_router.get("/projects/{ref}/events/stream")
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


def create_app() -> tuple[FastAPI, Door]:
    """Build one server instance and the MCP door it owns (docs/09 `main.py`).

    The door is constructed here, not module-level and shared: its session manager's
    `run()` is one-shot per instance (*verified against `mcp` 2.3.0), so an app that
    reused a door would be a second server that cannot start — and several boards do
    run over this code at once: uvicorn, this module's instance, one test per board
    file. A server and its door are therefore built and returned as a pair.

    The parent's lifespan is where the door's session manager is entered: Starlette
    does not run a mounted sub-app's own lifespan (*verified), and the housekeeping
    task and the door start and stop together — a server that stopped serving stopped
    sweeping leases, and a door whose generator dies takes the app down with it.
    """

    door = Door()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[Mapping[str, Any]]:
        """Start the housekeeping task and the door; stop both when the server stops.

        The yielded mapping is Starlette's startup state: nothing extra is handed out
        at M0/M1, so it is empty rather than absent (the protocol asks for a mapping).
        """

        task = asyncio.create_task(housekeeping())
        try:
            async with door.manager.run():
                yield {}
        finally:
            task.cancel()

    application = FastAPI(
        title="kabanai",
        description="Board server: REST transports over the same service layer MCP tools use.",
        lifespan=lifespan,
    )
    application.add_exception_handler(Rejected, render_refusal)
    for module_router in (
        projects_router,
        actors_router,
        cards_router,
        attempts_router,
        gitops_router,
        feed_router,
    ):
        application.include_router(module_router)

    # The mount goes last, and at `/`: the door answers the whole configured
    # `serving.mcp_path` inside its own ASGI app (docs/09, recipe §3), and Starlette
    # tries routes in the order they were added — a catch-all ahead of the REST
    # routers would swallow them instead of falling through to the door.
    application.mount("/", door.app, name="mcp")
    return application, door


#: One instance per import of this module: what uvicorn (`kabanai.main:app`) and the
#: SSE test want. A test that needs its own server calls `create_app()` — the door
#: this pair carries can be started exactly once.
app, board_door = create_app()
