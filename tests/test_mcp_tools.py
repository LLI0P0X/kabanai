"""KBN-3: the agent loop's tools, over the door (docs/06).

Three tiers, all against a real board, a real bearer and a real MCP client:

* discovery — the door offers the whole docs/06 table, in its order: the tools
  M1 builds, and the declared boundaries that were installed alongside them
  since KBN-7 — a list now **empty**: `record_review` left it with M2's review
  service (KBN-73), `create_subtask` with M2's child mint (KBN-74),
  `split_card` with M2's split (KBN-75), and `request_merge` with M2's merge
  grant (KBN-79 — tests/test_request_merge.py walks the built tool;
  tests/test_boundary_tools.py keeps the signature-and-silence promise the
  boundary owed), so all 24 rows act (`get_skills` joined at the end with
  M4's first card, KBN-87) and tests/test_create_subtask.py,
  tests/test_split_card.py and tests/test_request_merge.py walk the built tools;
  the amended rows' argument shapes are what the client reads back as a schema;
* equality — `list_cards`, `get_card` and `get_card_raw` over the wire answer
  byte-for-byte what the service layer answers, so the door is a transport over
  one service layer rather than a second implementation (docs/06, docs/09);
* the loop's own rules — `claim_task` and `complete_attempt` are idempotent per
  `attempt_id` (a retry after a lost response re-answers the same lease and the
  same close, and writes one `events` row each), an explicit `heartbeat` pushes
  the lease forward and is audited, and closing belongs to the producer: an
  agent naming another actor's attempt answers `NOT_LEASE_HOLDER`, so an
  `attempt.completed` is never audited for a session that did not make one.

The refusals are bodies, not crashes: an empty queue is `NO_TASK`, and a call
that names neither an attempt nor a project asks for the id it needs.

A test that drives the CLI stays synchronous — the CLI runs its own event loop,
so the wire work is reached through `asyncio.run` around a helper instead of an
async body (the pattern tests/test_budget_caps.py uses).
"""

import asyncio

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.service import history
from kabanai.modules.cards.service import find_card, list_rows, payload, raw
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: docs/06's whole table, in the doc's own order: the tools this build acts and
#: the declared boundaries KBN-7 installs beside them, so a client discovers the
#: gap instead of guessing that a missing tool is a bug.
DOCS06_TABLE = [
    "whoami",
    "next_task",
    "claim_task",
    "heartbeat",
    "get_card",
    "get_card_raw",
    "list_cards",
    "get_attempts",
    "update_card",
    "move_stage",
    "complete_attempt",
    "post_debrief",
    "add_comment",
    "get_comments",
    "flag_card",
    "unlink_card",
    "create_subtask",
    "split_card",
    "link_branch",
    "record_review",
    "request_merge",
    "report_branch_state",
    "get_branch",
    "get_skills",
]
#: docs/06's "Declared, not built": the set is now **empty** — `record_review`
#: left it with KBN-73's review service, `create_subtask` with KBN-74's child
#: mint, `split_card` with KBN-75's split, and `request_merge` with KBN-79's
#: merge grant; tests/test_reviews_module.py, tests/test_create_subtask.py,
#: tests/test_split_card.py and tests/test_request_merge.py walk the built
#: tools, and tests/test_boundary_tools.py keeps the signature-and-silence
#: promise the boundary owed a client. Every row of the table acts now.
DECLARED_NOT_BUILT: frozenset[str] = frozenset()


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One tool call over the wire, through a door of its own: the body it answered."""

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


def _to_ready(key: str) -> list[list[str]]:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    return [
        ["card", "move", key, "--to", "refinement", "--actor", "llipox", "--reason", "spec"],
        ["card", "move", key, "--to", "ready", "--actor", "llipox", "--reason", "shaped"],
    ]


async def _audit(card_ref: str, type_name: str) -> int:
    """How many events of one type this card's row already owns (docs/09: one per write)."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return len(await feed(conn, card_id=card.id, type_in={type_name}))


async def _attempt_count(card_ref: str) -> int:
    """How many attempt rows this card carries."""

    async with readonly() as conn:
        return len(await history(conn, card_ref=card_ref))


async def _actor_id(name: str) -> str:
    """An actor's id: a gate's details name ids, not the names a test chose."""

    async with readonly() as conn:
        return (await actor_of(conn, name)).id


async def test_the_door_offers_every_row_of_the_table_it_declares() -> None:
    """Discovery is the registry: docs/06's table, in its order, every row acting.

    The boundary list is empty since KBN-79 (`request_merge` was its last row),
    so the check below holds vacuously — and the promise it guarded survives in
    tests/test_boundary_tools.py: a built row still declares its signature, and
    a granting call still writes nothing.
    """

    async with Client(Door().server, raise_exceptions=True) as client:
        offered = [tool.name for tool in (await client.list_tools()).tools]
    assert offered == DOCS06_TABLE, "the door's registry and docs/06's table must agree, in order"
    missing = [name for name in DECLARED_NOT_BUILT if name not in offered]
    assert not missing, f"a declared boundary hid behind the door: {missing}"


async def test_the_amended_rows_reach_the_schema_the_client_reads() -> None:
    """The M1 amendments are in the schema: the pick names a project, a scan ends."""

    async with Client(Door().server, raise_exceptions=True) as client:
        schemas = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
    assert schemas["next_task"]["required"] == ["project"], "a pick that named none would guess"
    assert schemas["list_cards"]["required"] == ["project", "limit"], (
        "a scan has an end the caller chose"
    )
    assert schemas["heartbeat"].get("required", []) == [], "both ids are optional, one is needed"
    assert schemas["post_debrief"]["required"] == [
        "attempt_id",
        "failure_class",
        "summary",
        "pointers",
    ], "an agent with no pointer yet passes {} rather than skipping the key"


async def test_list_cards_over_the_wire_is_the_service_queue(played) -> None:
    """The door hands the projection the service built, reshaped by nothing."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    over_wire = await _wire(tokens["kaban"], "list_cards", {"project": "kaban", "limit": 5})
    async with readonly() as conn:
        over_service = await list_rows(conn, project_ref="kaban", limit=5)
    assert over_wire == {"cards": over_service}, "the door reshaped the queue"
    assert not any("description" in row for row in over_wire["cards"]), (
        "prose belongs to `get_card`, one card at a time"
    )


async def test_get_card_over_the_wire_is_the_payload_the_service_renders(played) -> None:
    """The door restates the service rendering, and this test asks only that.

    Parity with the terminal's `kabanai card show --payload` is walked in
    tests/test_card_payload_read.py (KBN-42), where the two doors' bodies are
    compared to each other. This one never asked the other door, so it no
    longer claims to have: a docstring asserting more than its own assertion
    measures is how a false parity sentence survives review.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    over_wire = await _wire(tokens["kaban"], "get_card", {"card_key": "KBN-1"})
    async with readonly() as conn:
        over_service = await payload(conn, card_ref="KBN-1")
    assert over_wire == {"key": "KBN-1", "payload": over_service}, "the door restated the card"


async def test_get_card_raw_over_the_wire_is_the_exact_card(played) -> None:
    """The exact view is uncapped and un-shaded: the whole row, links included."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    over_wire = await _wire(tokens["kaban"], "get_card_raw", {"card_key": "KBN-1"})
    async with readonly() as conn:
        over_service = await raw(conn, card_ref="KBN-1")
    assert over_wire == over_service, "the raw view and the service disagree"


def test_idempotency_a_retried_claim_is_the_same_lease(played, call) -> None:
    """docs/06 idempotency: a retry after a lost response gets the lease it holds.

    One lease row and one audit row for two calls — a second attempt row would
    hand the same card to two sessions, and a second `attempt.started` would
    audit a lease nobody made.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for argv in _to_ready("KBN-1"):
        assert call(argv)[0] == 0, "the board refused a legal stage move"
    first = _call(tokens["kaban"], "claim_task", {"card_key": "KBN-1"})
    assert first.get("attempt"), f"the claim answered no lease: {first}"
    second = _call(tokens["kaban"], "claim_task", {"card_key": "KBN-1"})
    assert second == first, "a retry extended the window instead of re-answering the lease"
    assert asyncio.run(_attempt_count("KBN-1")) == 1, "two claims, two attempt rows"
    assert asyncio.run(_audit("KBN-1", "attempt.started")) == 1, "two claims, one audit row"


def test_idempotency_a_retried_close_writes_one_event(played, call) -> None:
    """The second `complete_attempt` re-answers the row; it does not close it twice."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for argv in _to_ready("KBN-1"):
        assert call(argv)[0] == 0, "the board refused a legal stage move"
    claimed = _call(tokens["kaban"], "claim_task", {"card_key": "KBN-1"})
    attempt = str(claimed["attempt"])
    wanted = {"attempt": attempt, "status": "completed", "outcome": "success"}
    close = {"attempt_id": attempt, "outcome": "success"}
    closed = _call(tokens["kaban"], "complete_attempt", close)
    assert closed == wanted, "the close answered something other than the row it closed"
    again = _call(tokens["kaban"], "complete_attempt", close)
    assert again == closed, "a retry of the close re-opened the answer instead of the row"
    assert asyncio.run(_audit("KBN-1", "attempt.completed")) == 1, "two closes, two audits"


def test_closing_belongs_to_the_producer(played, call) -> None:
    """An MCP tool names no actor, so the bearer is the only caller there is.

    The second agent holds a token that reaches the project — the door opens for
    it — and the gate lives in the service layer: naming another actor's attempt
    answers `NOT_LEASE_HOLDER` for both the close and the refresh, while the
    producer closes its own row and only its own lease moves.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for name in ("producer-one", "producer-two"):
        code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", "1"])
        assert code == 0, f"the board refused the agent: {err}"
        code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
        assert code == 0, f"the board refused to mint a token: {err}"
        tokens[name] = str(body["token"])
    for argv in _to_ready("KBN-1"):
        assert call(argv)[0] == 0, "the board refused a legal stage move"
    claimed = _call(tokens["producer-one"], "claim_task", {"card_key": "KBN-1"})
    assert claimed.get("attempt"), f"an agent's claim answered no lease: {claimed}"
    attempt = str(claimed["attempt"])
    close = {"attempt_id": attempt, "outcome": "success"}
    closed = {"attempt": attempt, "status": "completed", "outcome": "success"}
    owner, caller = (
        asyncio.run(_actor_id("producer-one")),
        asyncio.run(_actor_id("producer-two")),
    )
    stolen = _call(tokens["producer-two"], "complete_attempt", close)
    assert stolen["error"]["code"] == "NOT_LEASE_HOLDER", "an agent closed someone else's attempt"
    assert stolen["error"]["details"] == {"owner": owner, "caller": caller}, (
        "the refusal names both sides of the gate"
    )
    renewal = {"attempt_id": attempt, "project": "kaban"}
    refreshed = _call(tokens["producer-two"], "heartbeat", renewal)
    assert refreshed["error"]["code"] == "NOT_LEASE_HOLDER", "an agent renewed someone else's lease"
    own = _call(tokens["producer-one"], "complete_attempt", close)
    assert own == closed, "the producer closed its own row"
    assert asyncio.run(_audit("KBN-1", "attempt.completed")) == 1, (
        "only the producer's close was audited"
    )


def test_a_heartbeat_pushes_the_lease_it_holds_forward(played, call) -> None:
    """docs/06 M1 amendment: the explicit refresh is the only renewal at M1."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for argv in _to_ready("KBN-1"):
        assert call(argv)[0] == 0, "the board refused a legal stage move"
    claimed = _call(tokens["kaban"], "claim_task", {"card_key": "KBN-1"})
    held = asyncio.run(_audit("KBN-1", "lease.touched"))
    refreshed = _call(
        tokens["kaban"],
        "heartbeat",
        {"attempt_id": claimed["attempt"], "project": "kaban"},
    )
    assert refreshed["attempt"] == claimed["attempt"], "the refresh moved to another row"
    assert refreshed["lease_expires_at"] > claimed["lease_expires_at"], "it extends, not echoes"
    assert refreshed["heartbeat_at"], "the refresh is auditable, not invisible"
    assert asyncio.run(_audit("KBN-1", "lease.touched")) == held + 1, "the refresh wrote its event"


def test_an_empty_queue_and_an_unnamed_target_are_named_refusals(played) -> None:
    """Neither refusal is a crash: both are bodies carrying a code and a message."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    empty = _call(tokens["kild"], "next_task", {"project": "kild"})
    assert empty["error"]["code"] == "NO_TASK", "an empty queue is a named answer, not a crash"
    assert empty["error"]["details"]["project"] == "kild", "the answer names the queue it read"
    unnamed = _call(tokens["kaban"], "heartbeat", {})
    assert unnamed["error"]["code"] == "UNKNOWN_PROJECT", "a call that names nothing asks for it"
    assert "needs the attempt to refresh or the project" in unnamed["error"]["message"]
