"""KBN-2: the MCP door's bearer is whatever `authenticate` says it is (docs/06 auth).

Both tiers run against the real board file the `played` fixture walked, with a token
`issue_token` really minted:

* the verifier alone — a real bearer presents its actor and its token's own scope
  strings, a bogus bearer presents nobody (the protocol's only answer is "not
  usable", which the SDK turns into `401 invalid_token`);
* the wire — a real MCP client over ASGI into a door of its own, so the bearer is
  checked by the SDK stack before the handler runs and `whoami` answers byte-for-byte
  the dict the service produced: the same call REST's `GET /whoami` makes.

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
from kabanai.mcp import Door
from kabanai.mcp.verifier import BoardVerifier
from kabanai.modules.actors.repo import find_token
from kabanai.modules.actors.service import authenticate, present
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError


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
