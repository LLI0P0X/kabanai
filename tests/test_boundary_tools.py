"""KBN-7: the four tools docs/06 declares but does not build.

docs/06's "Declared, not built": `create_subtask`, `split_card`, `record_review` and
`request_merge` keep their signatures in the tool table — the cards and the 02/07 prose
already name them — and the door installs them, so a client discovers the gap instead
of guessing that a missing tool is a bug. Every answer is the same body, `NOT_IMPLEMENTED`
and a message naming the tool, and nothing else: a boundary resolves no names and reads
no board, so it cannot answer a card refusal, an id refusal or a level gate that would
each be a partial rule the doc promises a boundary is not.

What is asserted, through the same wire the built tools use: the four refusals are
bodies rather than crashes even when the arguments name an attempt the board never made;
the board is silent across all four (its audit rows, one card's exact `updated_at` and the
project's card count are what they were before the calls); the installed rows still
advertise the argument shapes their table row requires and explain themselves in the
discovery a client reads; the answer comes before any gate the row declares, so an L1
agent calling `record_review` is refused rather than silently passed; and a live lease
with a real attempt row still gets the boundary, so the refusal is about the service M2
writes and not about the arguments being fake.

The CLI walk stays synchronous (the CLI owns an event loop, so it is never called from
inside one) and reaches the wire through `asyncio.run` around a helper — the pattern
tests/test_mcp_tools.py uses.
"""

import asyncio

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.events.bus import feed
from kabanai.mcp import Door
from kabanai.modules.actors.service import authenticate
from kabanai.modules.attempts.service import next_task
from kabanai.modules.cards.service import list_rows, raw
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: docs/06's four declared rows, each called with the argument set the row declares —
#  including an attempt id the board never made, since a boundary resolves no names
#  and therefore cannot answer `UNKNOWN_ATTEMPT` instead.
DECLARED_CALLS: dict[str, dict] = {
    "create_subtask": {
        "parent_key": "KBN-1",
        "title_en": "a child card",
        "description_en": " prose an L2 refiner would shape",
        "priority": 2,
        "domain": "code",
        "acceptance": [{"id": "a1", "text": "it renders", "kind": "test"}],
    },
    "split_card": {"card_key": "KBN-1", "children": [{"title_en": "one half"}], "keep": "none"},
    "record_review": {
        "card_key": "KBN-1",
        "attempt_id": "an-attempt-the-board-never-made",
        "items": [{"id": "a1", "pass": True}],
        "verdict": "approved",
    },
    "request_merge": {"card_key": "KBN-1"},
}
#: the same rows' required arguments, as the table above declares them: a client
#  writing the call in advance is only satisfied if the door still advertises them.
DECLARED_REQUIRED: dict[str, list[str]] = {
    "create_subtask": ["parent_key", "title_en", "description_en", "priority", "domain"],
    "split_card": ["card_key", "children", "keep"],
    "record_review": ["card_key", "attempt_id", "items", "verdict"],
    "request_merge": ["card_key"],
}


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One call over the wire, through a door of its own: the body it answered."""

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {token}"},
    )
    async with door.manager.run(), Client(
        streamable_http_client(f"{origin}{door.path}", http_client=http),
        raise_exceptions=True,
    ) as client:
        answer = await client.call_tool(tool, arguments)
    assert answer.structured_content is not None, "a handler answer reaches the client structured"
    return dict(answer.structured_content)


def _call(token: str, tool: str, arguments: dict) -> dict:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


async def _written() -> tuple[int, tuple[str, str, str], int]:
    """Everything one of the four could have written, in one comparable shape.

    Every audit row on the board, one card's exact `updated_at` and stage, and how many
    cards the project owns: docs/06 promises a tool that answers `NOT_IMPLEMENTED`
    writes nothing, so minting a card, moving a stage or auditing a write all show here.
    """

    async with readonly() as conn:
        events = len(await feed(conn))
        card = await raw(conn, card_ref="KBN-1")
        rows = await list_rows(conn, project_ref="kaban")
    return events, (card["key"], card["updated_at"], card["stage"]), len(rows)


async def _claimed(token: str) -> dict:
    """A real claim on a real card: the live lease and row the review would need."""

    async with transaction() as conn:
        who = await authenticate(conn, presentation=token)
        card, attempt = await next_task(conn, project_ref="kaban", actor_id=who.id)
        return {"attempt": attempt.id, "card": card.key}


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _ready_up(call, key: str) -> None:
    """The two moves a `backlog` card needs before a pick or a claim is legal."""

    for argv in (
        ["card", "move", key, "--to", "refinement", "--actor", "llipox", "--reason", "spec"],
        ["card", "move", key, "--to", "ready", "--actor", "llipox", "--reason", "shaped"],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"the board refused a legal move: {err}"


async def test_the_door_offers_the_boundary_with_the_shape_its_row_declares() -> None:
    """Discovery is the promise: the four rows, their arguments, their own explanation.

    A client that cannot discover a tool guesses a missing one is a bug; a discovered
    boundary says what it is in the schema and keeps the arguments its row declared, so
    a client written against docs/06 still compiles its call against the door.
    """

    async with Client(Door().server, raise_exceptions=True) as client:
        listed = {
            tool.name: (tool.input_schema, tool.description)
            for tool in (await client.list_tools()).tools
        }
    for name, required in DECLARED_REQUIRED.items():
        schema, description = listed[name]
        assert schema.get("required", []) == required, f"{name} stopped declaring its row"
        assert description is not None, "discovery carries the row's own explanation"
        assert "declared, not built" in description, "the answer explains what it is"


async def test_not_implemented_is_the_only_answer_a_boundary_gives(played) -> None:
    """The refusal is a body, and it is the same body whichever row is called.

    The arguments name a parent, children, a verdict — and an attempt id the board
    never made: `UNKNOWN_ATTEMPT` would mean a lookup happened, and a `BUDGET` or a
    level gate would mean a rule half-ran. None of it is read, so the body carries
    only `error`, the code docs/06 names, with no ids in details.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for name, arguments in DECLARED_CALLS.items():
        body = await _wire(tokens["kaban"], name, arguments)
        assert set(body) == {"error"}, f"{name} answered more than a refusal"
        error = body["error"]
        assert error["code"] == "NOT_IMPLEMENTED", f"{name} answered a different code"
        assert name in error["message"], "the answer names the row it refused"
        assert "nothing was written" in error["message"], "the answer states the silence"
        assert error.get("details") is None, "a boundary reads no board, so it names no ids"


async def test_not_implemented_leaves_the_board_silent(played) -> None:
    """docs/06's promise, checked against the board rather than of the code."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    before = await _written()
    for name, arguments in DECLARED_CALLS.items():
        await _wire(tokens["kaban"], name, arguments)
    assert await _written() == before, "a declared boundary touched the board"


def test_not_implemented_comes_before_the_gate_its_row_declares(played, call) -> None:
    """docs/05's L1 `record_review` sentence, at the only tier M1 has.

    docs/05 promises an L1 agent calling `record_review` gets a permission error and
    never a silent pass. M1 has no review service to gate — so the answer is
    `NOT_IMPLEMENTED`, which is a refusal and cannot be mistaken for a recorded
    review; the level gate the row declares lands in M2 with the rule behind it.
    """

    token = _agent(call, "l1-reviewer", 1)
    answer = _call(token, "record_review", DECLARED_CALLS["record_review"])
    assert answer["error"]["code"] == "NOT_IMPLEMENTED", "an L1 review call was silently passed"
    assert set(answer) == {"error"}, "the body is the boundary's one answer, nothing else"
    assert answer["error"].get("details") is None, "the refusal names no actor and no board ids"


def test_a_live_attempt_still_gets_not_implemented(played, call) -> None:
    """The refusal is about the missing service, not about the arguments being fake.

    A card moved to `ready` and picked by an agent leaves a live lease and a real
    attempt row — the exact target `record_review` and `request_merge` would act on —
    and the answer is still the boundary: the grant is M2's, and the door gives the
    card no stage it did not earn and no audit row it did not write.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _ready_up(call, "KBN-1")
    token = _agent(call, "claimer", 1)
    claimed = asyncio.run(_claimed(token))
    assert claimed["card"] == "KBN-1", "the pick took another card"
    before = asyncio.run(_written())
    for name in ("record_review", "request_merge"):
        arguments = dict(DECLARED_CALLS[name], attempt_id=claimed["attempt"])
        answer = _call(tokens["kaban"], name, arguments)
        assert answer["error"]["code"] == "NOT_IMPLEMENTED", "a live attempt made it start acting"
    assert asyncio.run(_written()) == before, "the boundary wrote something it promised not to"
