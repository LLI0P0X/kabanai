"""The composition root: app, routers, transports, housekeeping (docs/09 `main.py`).

Nothing here holds a rule — writes go through module services, refusals are raised
by them and rendered once. What belongs to the composition root is the wiring the
design names: the five module REST routers, the event feed and its SSE form (docs/09:
"the event row doubles as the SSE outbox"), the one refusal shape every transport
shares, the lease housekeeping task (docs/09: an asyncio task on `housekeeping.tick_s`,
no external cron), and the road from this app's router to the MCP door.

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
from starlette._utils import get_route_path
from starlette.datastructures import URLPath
from starlette.routing import BaseRoute, Match, NoMatchFound
from starlette.types import ASGIApp, Receive, Scope, Send

from .core.config import resolve_system_settings
from .core.db import readonly, transaction
from .core.errors import BUSY, Rejected, refusal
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

    A sweep the **store** refuses costs that tick, not the house. `BUSY` is the code
    docs/06-conventions names for a writer that will not hand over the lock inside
    `database.busy_timeout_ms`, and docs/09 says what a caller does with it — run the
    same call again. A background task has no caller to do that, so the retry here is
    the next tick, and the sleep at the top of the loop is what keeps a contended
    store from turning the house into a spin. The cost of a missed sweep is visible on
    the board itself: the dead lease stays live, so its card stays held and
    unclaimable (`ALREADY_CLAIMED`) until a later tick gets the lock.

    The catch is deliberately only for `BUSY`, and `BUSY` is the one code no service
    raises (docs/06-conventions). Any other refusal out of a sweep means the sweep met
    board data it has no rule for; looping on that would hide the single fact an
    operator could act on, so it is raised and the task ends with it.
    """

    tick = resolve_system_settings().housekeeping.tick_s
    while True:
        await asyncio.sleep(max(tick, 0))
        try:
            async with transaction() as conn:
                await expire_leases(conn)
        except Rejected as refused:
            if refused.data.code is not BUSY:
                raise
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


class _DoorRoute(BaseRoute):
    """The parent router's one road to the MCP door: the paths the door declares.

    Two mistakes bracket this rule, and docs/09 records both halves. A `Mount` at
    `serving.mcp_path` never matches a `POST` on the exact path the door declared:
    a `Mount` compiles `path + "/{path:path}"` and records what it consumed in
    `root_path` without touching `scope["path"]`, so the request answers `307`, the
    retried `POST /mcp/` reaches a child whose own route still expects `/mcp`, and
    the client gets a `404` it reads as "no such method" (*verified on these versions).
    A catch-all `Mount` at `/` — what this used to be — is the mirror mistake: a
    `Mount` matches everything under it and answers before the parent's Router gets
    its turn, so the door ends up in front of every route added later (the M3 static
    mount first) **and** it reshapes the parent's own refusals: a `POST` to a path the
    app has under `GET` stops being a `405` about a route it really has and becomes a
    `404` about one it does not, and a missing trailing slash stops being redirected.

    So this is a **route**, not a mount, and it matches only the paths the door itself
    declares (`Door.paths`, read off the built app) on exactly — no sub-paths, which is
    what makes "the door answers its declared paths and nothing else" literally true
    instead of true for the paths someone thought to test. Anything else answers
    `Match.NONE` and the parent's Router keeps walking: its partial match still means
    `405`, its `redirect_slashes` still means `307`, and its not-found is the single
    answer the parent gives — the seam the M3 mount replaces. There is no
    `Match.PARTIAL` here on purpose: this route has no sub-structure to half-match,
    and claiming one would steal the parent's own partial match.

    Being a route is also what keeps the door's session manager entered exactly once.
    A Router answers a `lifespan` scope through its own `lifespan` callable and never
    hands it to a route, and Starlette does not run a mounted sub-app's lifespan
    (*verified), so the parent's lifespan in `create_app()` is the only place the
    manager starts — which is the invariant docs/09 names, now held by the framework
    rather than by a branch in this class that could never run.
    """

    def __init__(self, door_app: ASGIApp, declared: tuple[str, ...]) -> None:
        self.door_app = door_app
        self.declared = declared

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        """`Match.FULL` on a declared path, `Match.NONE` on everything else."""

        if scope["type"] != "http":
            # The door speaks streamable HTTP; a websocket scope is the parent's to
            # refuse, and a `lifespan` scope never reaches a route in the first place.
            return Match.NONE, {}
        # The path this route is compared against is the one the **router** matches, not
        # the one the client sent: a server behind a prefix (`uvicorn --root-path=/kabanai`)
        # records what the prefix consumed in `root_path` and leaves `scope["path"]` alone,
        # so the raw path would be `/kabanai/mcp` against a declared `/mcp` and the door
        # would be denied its own address on exactly the deployment that is hardest to
        # debug. So the rule is the framework's, not a restatement of it: every route class
        # starlette ships strips the prefix this way, and a hand-written copy of that branch
        # tree would be a second rule able to drift from the routes standing beside it.
        # Where the rule lives is worth knowing before the next upgrade: on the starlette
        # this lock resolves (1.10.0) `get_route_path` is **defined** in `starlette._utils`,
        # and `starlette.routing` only imports it for its own use — its `__all__` does not
        # name it, so pyright is right to call that shorter import a private re-export. The
        # module with the underscore is the declared home; the name in `starlette.routing`
        # is an implementation detail a release is free to drop. `tests/test_mcp_door.py`
        # drives a non-empty `root_path` through this route, so a rename or a behaviour
        # change fails in the test run rather than behind a proxy.
        path = get_route_path(scope)
        if any(path == at for at in self.declared):
            return Match.FULL, {}
        return Match.NONE, {}

    def url_path_for(self, name: str, /, **path_params: Any) -> URLPath:
        """Nothing on this side of the seam is named after the door's inner routes.

        Raising `NoMatchFound` rather than inheriting `BaseRoute`'s
        `NotImplementedError` is what lets the parent's `url_path_for` keep walking its
        remaining routes and then answer the framework's own not-found.
        """

        raise NoMatchFound(name, path_params)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.door_app(scope, receive, send)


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

    # The door's route is appended last: Starlette tries routes in the order they were
    # added, so the REST routers answer first and the door is only reached on a path
    # they do not have. It is added as a route rather than `mount`ed so the parent keeps
    # its own partial-match and slash-redirect behaviour, and the M3 static mount lands
    # in the same queue rather than behind a catch-all (docs/09: the door answers
    # `serving.mcp_path` and its companion route, nothing else).
    application.router.routes.append(_DoorRoute(door.app, door.paths))
    return application, door


#: One instance per import of this module: what uvicorn (`kabanai.main:app`) and the
#: SSE test want. A test that needs its own server calls `create_app()` — the door
#: this pair carries can be started exactly once.
app, board_door = create_app()
