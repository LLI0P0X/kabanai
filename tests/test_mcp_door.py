"""KBN-2: the MCP door's bearer is whatever `authenticate` says it is (docs/06 auth).

Both tiers run against the real board file the `played` fixture walked, with a token
`issue_token` really minted:

* the verifier alone — a real bearer presents its actor and its token's own scope
  strings, a bogus bearer presents nobody (the protocol's only answer is "not
  usable", which the SDK turns into `401 invalid_token`);
* the wire — a real MCP client over ASGI into a door of its own, so the bearer is
  checked by the SDK stack before the handler runs and `whoami` answers byte-for-byte
  the dict the service produced: the same call REST's `GET /whoami` makes;
* the routing — the same client driven through the **assembled** app `create_app()`
  returns (docs/09: the parent's lifespan enters the door's `run()`, and the parent
  reaches the door through a route of its own that answers the door's declared paths and
  nothing else), which is what KBN-10 owes: an MCP path that works only while a test
  holds the door object is not a door the server serves.
* the boundary — the same assembled app answers a path the door did **not** declare with
  the parent's own not-found rather than with the door: mounting at `/` made the door a
  catch-all in front of every route added later (docs/09 names the M3 static mount
  first), so what the door must hand back is asserted as loudly as what it must keep.
  Handing back is not only about 404s: a catch-all mount also reshapes the parent's **own**
  refusals, so the `405` about a route the app really has and the `307` for a missing
  trailing slash are asserted here too — they are the fact a caller acts on, and a door
  that swallowed them would be changing the REST door's contract without being asked.
* the configured address — the door answers `serving.mcp_path` **as a setting**, so the
  test moves it and both halves follow: the moved path becomes the door's, and the path
  that used to be the default falls back to the parent.

A bearer the door cannot map is refused before any handler runs, so it never reaches
the service layer at all — and a bearer that maps to an actor but not to the project
a tool acts on is *not* refused here; the handler's own `authenticate` says `SCOPE_DENIED`
(see tests/test_rest_transport.py for the same code behind the other door).

What a client sees of that refusal is an `MCPError` inside a *nested* `ExceptionGroup` — the
SDK's TaskGroups wrap each other around the streamable-HTTP generator — so the test reads it
with `except*`; see docs/mcp-sdk-2.3.0-recipe.md §4 for the verified shape.
"""

import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.main import create_app
from kabanai.mcp import Door
from kabanai.mcp.tools import TOOLS
from kabanai.mcp.verifier import BoardVerifier
from kabanai.modules.actors.repo import find_token
from kabanai.modules.actors.service import authenticate, present
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

#: The parent app's own answer to a path it does not have — `Router.default`, which is
#: JSON here because FastAPI installs it. The door's not-found is Starlette's plain
#: `Not Found`, so the media type plus the body say **who** answered, which is exactly
#: the fact the boundary below asserts.
PARENT_404 = {"detail": "Not Found"}


def _answered_by_parent(answer: httpx2.Response) -> bool:
    """True when the parent app answered, not the door behind the route."""

    return (
        answer.status_code == 404
        and str(answer.headers.get("content-type", "")).startswith("application/json")
        and answer.json() == PARENT_404
    )


async def test_the_verifier_answers_authenticate(played) -> None:
    """The door's gate is the service's own answer, not a second interpretation."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    verifier = BoardVerifier()
    async with readonly() as conn:
        who = await authenticate(conn, presentation=tokens["kild"])
    granted = await verifier.verify_token(tokens["kild"])
    assert granted is not None, "the door refused a token the service accepted"
    assert granted.client_id == who.id, "the door invented an actor"
    assert granted.claims == {"kind": who.kind, "name": who.name}
    assert await verifier.verify_token("not-a-token") is None


async def test_the_door_carries_the_token_scopes(played) -> None:
    """The door hands the handler the token row's own scope strings, not a guess."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    verifier = BoardVerifier()
    async with readonly() as conn:
        row = await find_token(conn, tokens["kild"])
        granted = await verifier.verify_token(tokens["kild"])
    assert row is not None and granted is not None
    assert granted.token == tokens["kild"], "the door renamed the bearer"
    assert granted.scopes == json.loads(row.project_scopes), "the door invented scopes"


async def test_whoami_over_the_wire_is_the_service_answer(played) -> None:
    """The bearer reaches the handler through the SDK stack, and the body is the service's."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {tokens['kild']}"},
    )
    async with door.manager.run(), Client(
        streamable_http_client(f"{origin}{door.path}", http_client=http),
        raise_exceptions=True,
    ) as client:
        over_wire = (await client.call_tool("whoami", {})).structured_content
    async with readonly() as conn:
        over_service = await present(conn, presentation=tokens["kild"])
    assert over_wire == over_service, "one door reshaped the presentation"
    assert over_wire["name"] == "pavel" and over_wire["kind"] == "human"


async def test_a_bearer_that_maps_to_nobody_stops_at_the_door(played) -> None:
    """`None` from the verifier is the SDK's `401 invalid_token`, not our invention."""

    door = Door()
    origin = resolve_system_settings().serving.origin
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": "Bearer not-a-token"},
    )
    async with door.manager.run():
        # The door's own answer, before any JSON-RPC body is parsed.
        answer = await http.post(
            f"{origin}{door.path}",
            json={"jsonrpc": "2.0", "id": "probe-1", "method": "probe"},
            headers={"Accept": "application/json"},
        )
        assert answer.status_code == 401, "the door answered something other than 401"
        assert "invalid_token" in answer.text, "the door invented its own refusal body"

        # What a real client makes of that 401: an MCPError nested in its own TaskGroups
        # (recipe §4), so `except*` is what reads it — and no tool body, so no handler ran.
        reached: list[object] = []
        try:
            async with Client(
                streamable_http_client(f"{origin}{door.path}", http_client=http),
                raise_exceptions=True,
            ) as client:
                reached = [(await client.call_tool("whoami", {})).structured_content]
        except* MCPError:
            pass
        assert reached == [], "a bearer that maps to nobody reached the whoami handler"


async def test_no_bearer_at_all_is_a_refusal_not_a_crash(played) -> None:
    """The in-process client carries no transport, so no bearer: a named code, a body."""

    async with Client(Door().server, raise_exceptions=True) as client:
        body = (await client.call_tool("whoami", {})).structured_content
    assert body["error"]["code"] == "UNKNOWN_TOKEN"


async def test_the_assembled_app_serves_the_door_it_routes(played) -> None:
    """The MCP path answers through the app the server is, not a test's own door.

    KBN-1 reported `merged` for a commit main does not carry, and main routes no door at
    all: an MCP path only reachable by a door a test built is not a path the board serves.
    The lifespan entered here is the **app's** — Starlette does not run a mounted sub-app's
    own (docs/09, recipe §3, both *verified*), and the door is reached as a route rather
    than as a mount precisely so its session manager is entered exactly once, so this test
    also proves the app starts that manager instead of leaving it dead at the first
    request.
    """

    tokens: dict[str, str] = played["tokens"]
    application, door = create_app()
    origin = resolve_system_settings().serving.origin
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application),
        base_url=origin,
        headers={"Authorization": f"Bearer {tokens['kild']}"},
    )
    async with (
        application.router.lifespan_context(application),
        Client(
            streamable_http_client(f"{origin}{door.path}", http_client=http),
            raise_exceptions=True,
        ) as client,
    ):
        listed = await client.list_tools()
        assert {tool.name for tool in listed.tools} == {
            handler.__name__ for handler in TOOLS
        }, "the routed door lost a tool or invented one"
        over_door = (await client.call_tool("whoami", {})).structured_content
        rest = await http.get("/whoami")
    assert rest.status_code == 200, "the door's route swallowed a REST route"
    async with readonly() as conn:
        over_service = await present(conn, presentation=tokens["kild"])
    assert over_door == over_service, "the routed door reshaped the presentation"
    assert rest.json() == over_service, "the routed door shadowed the REST door's answer"


#: The address this test moves the door to. It is not a path the app has for any other
#: reason, so a door that ignored `serving.mcp_path` and mounted itself wherever it felt
#: like would answer one of the two assertions below and not both.
MOVED_MCP_PATH = "/board-mcp"


async def test_the_door_answers_the_mcp_path_the_settings_name(
    played, monkeypatch
) -> None:
    """`serving.mcp_path` is what the door answers, not a convention it carries.

    Reading the configured path off the built door is not a proof: a door that hardcoded
    its own address would report the same string the setting holds and answer it too. So
    the setting is **moved**, and both halves of the move are asserted — the new address
    reaches the door (its own `401 invalid_token`, which no parent route produces), and
    the address that used to be the default belongs to the parent again. A deployment that
    puts the board behind a gateway can choose this key; the test is what makes that key
    the thing the server obeys rather than a value that is merely stored.
    """

    monkeypatch.setenv("KABANAI_SERVING__MCP_PATH", MOVED_MCP_PATH)
    configured = resolve_system_settings().serving.mcp_path
    assert configured == MOVED_MCP_PATH, (
        "the overlay did not move `serving.mcp_path`, so nothing below tests a moved path"
    )
    application, door = create_app()
    assert door.path == configured, "the built door ignored the path the settings named"
    assert configured in door.paths, "the door does not declare the path it was configured to"
    origin = resolve_system_settings().serving.origin
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application),
        base_url=origin,
        headers={"Authorization": "Bearer not-a-token"},
    )
    probe = {"jsonrpc": "2.0", "id": "probe-1", "method": "probe"}
    async with application.router.lifespan_context(application):
        moved = await http.post(configured, json=probe, headers={"Accept": "application/json"})
        assert moved.status_code == 401 and "invalid_token" in moved.text, (
            f"the configured path {configured} did not reach the door: {moved.status_code}"
            f" {moved.text[:120]!r}"
        )
        old = await http.post("/mcp", json=probe, headers={"Accept": "application/json"})
        assert _answered_by_parent(old), (
            f"/mcp still belongs to the door after the path moved ({old.status_code}"
            f" {old.headers.get('content-type')!r}): {old.text[:120]!r}"
        )


async def test_the_route_hands_the_door_only_what_the_door_declares(
    played, monkeypatch, tmp_path
) -> None:
    """docs/09: the door answers `serving.mcp_path` and its companion, **on exactly** those.

    Two mistakes bracket the right answer, and both are *verified* on these pinned
    versions. `Mount("/", door.app)` made every path this app does not have the door's
    problem — `GET /` and `/index.html` answered out of the MCP stack, and the M3 static
    mount would have inherited a catch-all in front of it — and it also reshaped the
    parent's **own** refusals: a `POST` to a path the app has under `GET` stopped being
    the `405` about the route it really has, and a missing trailing slash stopped being
    the `307` the router would have issued. Mounting at `serving.mcp_path` is the mirror
    mistake: a `Mount` compiles `path + "/{path:path}"` and rewrites only `root_path`, so
    `POST /mcp` never matches it and the retried `POST /mcp/` reaches a child that still
    expects `/mcp` — 307 → 404 → `MCPError(-32601, "Not Found")`, against what
    docs/mcp-sdk-2.3.0-recipe.md §3 recorded as "both layouts work". What `main.py`
    installs instead is a **route** of the parent's own router, its declared set read off
    the built door rather than spelled out twice: it matches those paths exactly, so
    nothing below them is forwarded and the parent keeps answering its own `405` and `307`.
    Every half of that boundary is asserted here.
    """

    # The boundary this test pins is the door route's, and the M3 static mount
    # (KBN-81) owns two of the paths below once a build exists: `/` and
    # `/index.html` answer the built page — the parent answering, the door
    # still not — but this test's pin is the parent's own 404, and a tree with
    # `frontend/dist` present would make it depend on build state. Point the
    # served directory at a path no build owns, so the 404 shape stays asserted
    # exactly and the mount's own behaviour stays pinned in
    # `test_ui_skeleton.py`.
    monkeypatch.setenv("KABANAI_SERVING__STATIC_DIR", str(tmp_path / "no-build"))
    application, door = create_app()
    origin = resolve_system_settings().serving.origin
    http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application), base_url=origin)
    assert door.paths, "the door declared no routes, so the assertions below are vacuous"
    async with application.router.lifespan_context(application):
        for path in (
            "/",
            "/board",
            "/assets/app.js",
            "/index.html",
            f"{door.path}x",
            # A sub-path is the case an exact match decides: a `Mount` at the declared
            # path would hand `/mcp/anything` to the door, which is the catch-all again
            # one level down, and the door's own answer to it is a plain-text `Not Found`
            # the parent's JSON refusal is told apart from.
            f"{door.path}/sub",
        ):
            answer = await http.get(path)
            assert _answered_by_parent(answer), (
                f"{path} came out of the door ({answer.status_code}"
                f" {answer.headers.get('content-type')!r}) instead of being handed back:"
                f" {answer.text[:120]!r}"
            )
        #: `serving.mcp_path` plus the OAuth companion route the SDK registers beside
        #: it: the route may not keep either from the app that declared them.
        for path in door.paths:
            answer = await http.get(path)
            assert not _answered_by_parent(answer), (
                f"the route refused the door its own path {path}"
                f" ({answer.status_code} {answer.headers.get('content-type')!r})"
            )

        # The parent's own refusals, which the catch-all mount used to eat: these are the
        # facts a caller acts on — `allow` says what the route accepts, and a `307` with a
        # Location is how the REST door tells a client to retry the address it meant. A
        # door that answers them has changed the other door's contract without being asked.
        wrong_method = await http.post("/whoami")
        assert wrong_method.status_code == 405, (
            f"a POST to a GET-only REST route stopped being the parent's 405:"
            f" {wrong_method.status_code} {wrong_method.text[:120]!r}"
        )
        assert wrong_method.headers.get("allow") == "GET", (
            f"the 405 did not name the method the route really takes:"
            f" {dict(wrong_method.headers)}"
        )
        missing_slash = await http.get("/whoami/")
        assert missing_slash.status_code == 307, (
            f"a trailing slash stopped being the parent's redirect:"
            f" {missing_slash.status_code} {missing_slash.text[:120]!r}"
        )
        assert missing_slash.headers.get("location") == f"{origin}/whoami", (
            f"the redirect did not point back at the route: {dict(missing_slash.headers)}"
        )


#: The prefix a deployment can run the whole app behind (`uvicorn --root-path=/kabanai`,
#: an ASGI server setting, not a board setting — docs/09 has no key for it because the
#: board does not choose it). It is here because the route has to **know** about it:
#: a server behind a prefix hands every scope the full path plus a `root_path`, and a
#: route that compared declared paths against `scope["path"]` would deny the door its
#: own address on exactly the deployments that are hardest to debug.
PROXY_PREFIX = "/kabanai"


async def test_the_route_finds_the_door_behind_a_proxy_prefix(played) -> None:
    """The route strips what the server consumed, the same way the framework's router does.

    A real MCP client drives the prefixed address: a `200` on the door's path would
    also be answered by a route that forwarded everything, so the proof here is the
    handshake and a tool listing, which only a live session behind the door can give.
    """

    tokens: dict[str, str] = played["tokens"]
    application, door = create_app()
    origin = resolve_system_settings().serving.origin
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application, root_path=PROXY_PREFIX),
        base_url=origin,
        headers={"Authorization": f"Bearer {tokens['kild']}"},
    )
    async with (
        application.router.lifespan_context(application),
        Client(
            streamable_http_client(f"{origin}{PROXY_PREFIX}{door.path}", http_client=http),
            raise_exceptions=True,
        ) as client,
    ):
        listed = await client.list_tools()
        assert {tool.name for tool in listed.tools} == {
            handler.__name__ for handler in TOOLS
        }, "the door behind a prefix lost a tool or invented one"
        over_prefix = (await client.call_tool("whoami", {})).structured_content
        rest = await http.get(f"{PROXY_PREFIX}/whoami")
        board = await http.get(f"{PROXY_PREFIX}/board")
    assert rest.status_code == 200, (
        f"behind the prefix the door's route kept a REST route from the parent:"
        f" {rest.text[:120]!r}"
    )
    assert rest.json() == over_prefix, (
        "behind the prefix the two doors answered differently for the same bearer"
    )
    assert _answered_by_parent(board), (
        f"{PROXY_PREFIX}/board came out of the door behind the prefix"
        f" ({board.status_code} {board.headers.get('content-type')!r})"
    )


async def test_the_route_carries_the_doors_own_refusal(played) -> None:
    """The door's own `401` arrives unchanged through the route that hands it the request.

    The route is the parent's, the auth is the door's: a request that reaches the door is
    refused **inside** it, before any handler and before any board read, and what comes
    back is the door's answer rather than something the parent wrapped or restated.
    """

    application, door = create_app()
    origin = resolve_system_settings().serving.origin
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application),
        base_url=origin,
        headers={"Authorization": "Bearer not-a-token"},
    )
    async with application.router.lifespan_context(application):
        answer = await http.post(
            f"{origin}{door.path}",
            json={"jsonrpc": "2.0", "id": "probe-1", "method": "probe"},
            headers={"Accept": "application/json"},
        )
        assert answer.status_code == 401, "the door behind the route answered otherwise"
        assert "invalid_token" in answer.text, "the app invented its own answer"

        # What a client sees of that 401 through the route: the SDK's MCPError, wrapped in
        # nested ExceptionGroups (recipe §4) — read with `except*`, and no tool body.
        reached: list[object] = []
        try:
            async with Client(
                streamable_http_client(f"{origin}{door.path}", http_client=http),
                raise_exceptions=True,
            ) as client:
                reached = [(await client.call_tool("whoami", {})).structured_content]
        except* MCPError:
            pass
        assert reached == [], "a bearer that maps to nobody reached a handler anyway"
