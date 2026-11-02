"""KBN-61: the claim's live-lease fast path answers ahead of the `flags` consult.

`attempts.service.claim` (the claim opens at :172) reads the live lease before
it consults anything: the holder's idempotent re-claim returns at :198, and
the `parse_column("flags", …)` guard KBN-58 installed sits at :229. So a
caller that already holds a live lease on its own `in_progress` card gets
**that lease** back even when the card's stored `flags` text will not parse,
and the `MALFORMED_COLUMN` refusal falls only on a **fresh** claim — the claim
that would *open* a lease. That order is the board owner's ruling, and this
card moved no code to match a doc or a doc to match a new spec: docs/06 was
corrected first (legitimacy 2 where the `claim_task` row and the Idempotency
convention disagreed, legitimacy 1 for the re-claim case no passage covered),
and this file pins both sides of the ruled order against the code.

What this file pins:

* **the re-claim direction** — damage the `flags` of a card its holder is
  working, ask for that claim again at the terminal and again at the MCP door,
  and read the *same lease* back: same attempt row, same expiry, no second
  insert, no new `attempt.started` or `card.moved` row in the feed, the card
  keeps `in_progress`. The two bodies are compared **to each other** — one
  service call answers both doors, and the equal pair is the evidence;
* **a second caller is answered by the same fast path** — the loser of a
  damaged card's live lease gets `ALREADY_CLAIMED` naming the holder, **not**
  `MALFORMED_COLUMN`: the lease answers come before any column is read;
* **the fresh-claim direction** — a damaged card nobody holds still answers
  `MALFORMED_COLUMN` with `details.card` (the key the caller typed) and
  `details.column`, identically at both doors, and the refusal writes nothing
  (empty `attempt history`, `attempt current` answers `{"lease": null}`, the
  feed is byte-identical, the card keeps `ready`);
* **the order refuses damaged text, not claims** — a well-formed card still
  claims, and a well-formed `needs_human` card still answers the agent
  `ILLEGAL_MOVE {flag: needs_human}`. Without these two the pins above could
  pass by refusing every claim.

Every board-state claim is read back through the board's own verbs —
`attempt history`, `attempt current`, `events show`, `card show --payload`
(the payload view parses `context_pointers`, `acceptance` and `verification`,
never `flags`) — never through the database.

Damage is planted as stored bytes the way `tests/test_claim_column_consult.py`
and `tests/test_scan_column_shape.py` plant it — one named `sa.text` statement,
never composed — and it is always **unparseable** text: a well-formed value of
the wrong JSON kind is KBN-56's question, not this card's. Nothing else moved:
no repair verb for a stored column (KBN-49), no touch to `_open_infra_fix` or
to the `verification_results` reads (KBN-59, KBN-60), no settings key.

Both doors run through one board: the CLI caller the `call` fixture binds, and
an MCP door of its own per call (the wiring `tests/test_claim_column_consult.py`
set). Everything here is synchronous for the same reason: the CLI verbs run
their own event loop, so the door calls are wrapped, not awaited.
"""

import asyncio
import json
from typing import Any

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: One statement for the one column this file damages, named by column, exactly
#: as the earlier damage files write it: the order must be proven against the
#: store, not against a mocked row.
_DAMAGE = sa.text("update cards set flags = :value where id = :card")

#: Unparseable text, never a wrong-but-valid JSON kind (KBN-56 owns that).
_BAD_TEXT = "{needs_human: true"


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
    assert answer.structured_content is not None, (
        f"the door answered `{tool}` with no body at all: is_error={answer.is_error}"
    )
    return dict(answer.structured_content)


def _call(token: str, tool: str, arguments: dict) -> dict:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _door_ok(answer: dict) -> dict:
    """The success body a door call answered, and a loud fail over any refusal —
    this file's central ask is one that must **not** be refused."""

    if "error" in answer:
        raise AssertionError(f"the door refused where the ruled order answers: {answer}")
    return dict(answer)


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it.

    Parsing is the assertion: a `JSONDecodeError` out of the claim path is not a
    refusal body, so the call that let one out fails here instead of quietly
    comparing nothing.
    """

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over an unparseable column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _raw(token: str, key: str) -> dict:
    """The exact row, read back before it is damaged: the guard needs the id."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


def _poison(card_id: str) -> None:
    """Write unparseable text into one card's `flags`, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE, {"value": _BAD_TEXT, "card": card_id})

    asyncio.run(write())


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str) -> str:
    """One more card, created the way a human creates one: the terminal."""

    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before it joins the ready queue (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _stage(call, key: str) -> str:
    """The stage of a card whose compact `card show` refuses, read off the payload's
    own first line (`CARD <key> [<stage>] …`, docs/04) instead of the database: the
    payload view parses `context_pointers`, `acceptance` and `verification`, never
    `flags`, which is what makes it the read to ask about this card."""

    code, body, err = call(["card", "show", key, "--payload"])
    assert code == 0, f"the payload view refused a column it never renders: {err}"
    first = str(body["payload"]).splitlines()[0]
    assert first.startswith(f"CARD {key} ["), f"the payload does not open with the card: {first}"
    return first.split("[", 1)[1].split("]", 1)[0]


def _attempts_for(call, key: str) -> Any:
    """Every attempt row this board can name for one card: the terminal's `attempt
    history`, which is the door's `get_attempts` rows (docs/06)."""

    code, rows, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the board refused its own history: {err}"
    return rows


def _lease_for(call, actor: str) -> Any:
    """The live lease one actor holds in this project, through `attempt current`."""

    code, lease, err = call(["attempt", "current", "--project", "kaban", "--actor", actor])
    assert code == 0, f"the board refused its own lease read: {err}"
    return lease


def test_the_holder_reclaims_over_damaged_flags_and_reads_the_same_lease_back(
    played, call
) -> None:
    """The re-claim direction of the ruled order, pinned at both doors.

    One card, claimed by its holder, working `in_progress`; then its `flags`
    hold text that will not parse. Asking for that claim again is answered by
    the live-lease fast path (`attempts.service.claim`, the return at :198)
    **ahead of** the `flags` consult at :229 — at the terminal and at the MCP
    door alike — and the two bodies are compared to each other. The board
    reads back one attempt row, one unchanged lease, and a feed that gained no
    `attempt.started` or `card.moved` row. A second caller asking over the same
    damaged card gets `ALREADY_CLAIMED` naming the holder: the lease answers
    come first for it too, so the damaged column is never even read.
    """

    human = str(played["tokens"]["kaban"])
    second = _agent(call, "secondcaller", 2)
    key = _card(call, "a card its holder keeps working over unreadable flags")
    _to_ready(call, key)

    # The holder claims the card the legal way, from the terminal. The answer
    # is the lease: attempt id, stage, expiry — the body both doors project.
    code, first, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the first claim: {err}"
    assert first["stage"] == "in_progress", first
    board_before = _attempts_for(call, key)
    assert len(board_before) == 1, (
        f"the first claim did not write exactly one attempt: {board_before}"
    )
    lease_before = _lease_for(call, "llipox")
    feed_before = _feed(call)

    # Plant damage past every verb, then ask for that claim again. The ruled
    # order answers: the fast path at :198 returns the holder's lease, and the
    # consult at :229 never runs.
    _poison(str(_raw(human, key)["id"]))

    code, at_terminal, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, (
        f"the re-claim was refused over the column the ruled order never reads: {err}"
    )
    assert at_terminal == first, (
        f"the re-claim did not hand back the same claim answer:\n{at_terminal}\n{first}"
    )

    at_door = _door_ok(_call(human, "claim_task", {"card_key": key}))
    assert at_door == at_terminal, (
        f"the two doors answered one holder's re-claim differently:\n{at_door}\n{at_terminal}"
    )

    # The read-back, through the board's own verbs only: still exactly one
    # attempt row for this card, the same live lease with its expiry unmoved,
    # the card still `in_progress`, and a feed that gained neither a second
    # `attempt.started` nor a `card.moved` — nor, since docs/09 commits every
    # row change, event insert and `updated_at` bump as one transaction, any
    # write at all.
    assert _attempts_for(call, key) == board_before, "a re-claim wrote a second attempt row"
    assert _lease_for(call, "llipox") == lease_before, "a re-claim moved or replaced the lease"
    assert _stage(call, key) == "in_progress", f"the re-claim moved the card: {key}"
    assert _feed(call) == feed_before, "a re-claim wrote to the feed"

    # The other lease answer: a second caller of this damaged card is refused
    # `ALREADY_CLAIMED`, not `MALFORMED_COLUMN` — the guard answers it ahead of
    # the consult, naming the holder and the expiry, as the row types.
    loser = _door_error(_call(second, "claim_task", {"card_key": key}))
    assert loser["code"] == "ALREADY_CLAIMED", (
        f"the second caller was answered over the live lease, not ahead of the column: {loser}"
    )
    named = {"assignee": "llipox", "expires_at": first["lease_expires_at"]}
    assert loser["details"] == named, loser


def test_a_fresh_claim_of_a_damaged_card_still_refuses_by_name(played, call) -> None:
    """The fresh-claim direction, on one board beside the re-claim pin: the
    damaged column still refuses the claim that would **open** a lease — at
    both doors, with the pair in `details`, and the refusal writes nothing.

    This is the answer KBN-58 named and this card left standing byte-for-byte;
    it is pinned here again because a corrected order that stopped refusing
    fresh claims would be the same defect pointed the other way.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "freshbot", 2)
    key = _card(call, "a ready card nobody holds, whose flags will not parse")
    _to_ready(call, key)
    _poison(str(_raw(human, key)["id"]))
    feed = _feed(call)

    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code != 0, f"a fresh claim answered over an unreadable column: {body}"
    assert body == {}, f"a refused claim answered a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the fresh claim answered the damage without a name: {at_terminal}"
    )
    assert at_terminal["details"] == {"card": key, "column": "flags"}, (
        f"the refusal did not name the card and the column: {at_terminal}"
    )

    at_door_human = _door_error(_call(human, "claim_task", {"card_key": key}))
    assert at_door_human == at_terminal, (
        f"the two doors answered one damaged column differently:\n{at_door_human}\n{at_terminal}"
    )
    at_door_bot = _door_error(_call(bot, "claim_task", {"card_key": key}))
    assert at_door_bot == at_terminal, (
        f"the claim answered human and agent differently:\n{at_door_bot}\n{at_terminal}"
    )

    # Nothing of a refused claim lands: no attempt row, no lease, the card
    # keeps `ready`, the feed gained no row.
    assert _attempts_for(call, key) == [], f"a refused claim wrote an attempt row: {key}"
    assert _lease_for(call, "freshbot") == {"lease": None}, "a refused claim left a lease"
    assert _stage(call, key) == "ready", f"the refused claim moved the card: {key}"
    assert _feed(call) == feed, "a refused claim touched the feed"


def test_the_order_refuses_damaged_text_and_not_the_claim_itself(played, call) -> None:
    """The other direction, without which the pins above prove nothing: an ask
    that refused every claim would pass them all.

    A `ready` card with `needs_human` set the legal way (through the door's own
    `flag_card`, over a column that parses) still answers the agent
    `ILLEGAL_MOVE {flag: needs_human}` — the consult runs where it always ran
    and the guard still guards — and still lets the human claim it. A plain
    well-formed card is claimed by the agent at the door like always.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "waitbot", 2)
    waiting = _card(call, "a human-waiting card the board can read")
    _to_ready(call, waiting)
    answer = _call(human, "flag_card", {"card_key": waiting, "set": {"needs_human": True}})
    assert "error" not in answer, f"the board refused to set the flag: {answer}"

    refused = _door_error(_call(bot, "claim_task", {"card_key": waiting}))
    assert refused["code"] == "ILLEGAL_MOVE", (
        f"a well-formed needs_human card stopped answering the agent: {refused}"
    )
    assert refused["details"] == {"flag": "needs_human"}, refused

    code, body, err = call(["attempt", "claim", waiting, "--actor", "llipox"])
    assert code == 0, f"a human was refused over a column the board can read: {err}"
    assert str(body["key"]) == waiting and body["stage"] == "in_progress", body

    free = _card(call, "a plain ready card")
    _to_ready(call, free)
    claimed = _door_ok(_call(bot, "claim_task", {"card_key": free}))
    assert str(claimed["key"]) == free and claimed["stage"] == "in_progress", claimed
