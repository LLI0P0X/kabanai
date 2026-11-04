"""KBN-64: the `flags` shape guard stops at the column's outer kind.

A wrong *value* kind inside that object is read as it stands.

docs/06 describes one set — `MALFORMED_COLUMN` — and until this card it bounded that
set's reach across **asks** (reads, consults, scans) without ever bounding its reach
**into a column**. The board owner settled the second bound at refinement
(2026-11-04), and docs/06 now states it beside the trigger: the set answers "this
column was declared to hold JSON and holds something else", which is a question about
the column's **outer** kind. docs/03's `cards.flags` DDL types the column TEXT with a
default of `{}` and names no key grammar; the keys sit in the comment beside it, and a
comment is not DDL. So the flag keys and their value kinds are a **write-side** fact,
enforced once by `cards.service.flag` and nowhere at read.

What that ruling makes testable, and what this file pins at both doors:

* **a stored `flags` of `{"needs_human": "yes"}` is not refused by name**. The column
  holds the object docs/03 declares, so the claim consult, the flag consult and a
  listing filtered by `flag` each read that value **as it stands**. Pinned as behavior,
  not as an absence: the agent's claim succeeds, the flag write merges the map and
  re-stores the string verbatim, the filtered listing includes the card. Those three
  reads are pinned that way on purpose — a later "repair" that turns one of them into a
  `MALFORMED_COLUMN` refusal would be a spec decision this card's ruling says nobody has
  made yet;
* **the green direction, in the same tests**: a well-formed `{"needs_human": true}`
  still answers an agent's claim `ILLEGAL_MOVE {flag: needs_human}` at both doors and
  still lets the human take the card, so the guard's read really does reach the value;
  and the flag write still refuses that same bad value **by name** —
  `ILLEGAL_MOVE "flag needs_human is a boolean"` — which is the write-side authority the
  ruling points at, run as a call rather than asserted in prose;
* **the outer kind still answers the code, `details` unchanged**: `flags` holding `[]`
  (not an object at all) and `flags` holding text that will not parse still refuse the
  claim consult and the flag consult with `MALFORMED_COLUMN` carrying the `card`/`column`
  pair, and still refuse a filtered listing as a whole with `malformed` and `count`. The
  family pins those halves already (`tests/test_column_kind_shape.py`,
  `tests/test_scan_column_shape.py`); they are re-pinned here because the ruling asks for
  the pair *inside* these tests, as the boundary this new pin sits against. Nothing here
  widens them or narrows them.

Two facts about the asks, both already in docs/06 and both load-bearing here:

* the consults ask different questions of the same value. The claim guard and the queue
  ask whether `needs_human` **is** `True`; a `flag` listing filter asks truthiness. So a
  stored `"yes"` hides the card from an agent's claim and still shows it in the
  escalation listing. That asymmetry is pinned rather than smoothed over — it is the
  first thing a card about a flag-key grammar would have to decide;
* `flag_card` has exactly one write door (docs/06: the CLI grammar names no flag
  sibling), so its half of this file runs at the door and reads the result back at both
  doors — the door's `get_card_raw` and the terminal's `card show`, which parses `flags`
  through the same service parse (KBN-46).

Damage is planted the way the family plants it — one named `sa.text` statement, never
composed — keyed by card **key**, because the exact-row reads (`get_card_raw`,
`card show`) parse the very column they damage. Planting means writing past every verb,
which is the state docs/06 assumes for stored damage; the write path refuses the same
value, and that refusal is one of the assertions below.

Both doors run over one board: the CLI caller the `played`/`call` fixtures bind, and an
MCP door of its own per call (`tests/test_list_column_shape.py`). Everything here is
synchronous because the CLI verbs run their own event loop, so door calls are wrapped in
`asyncio.run`, not awaited.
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

#: The stored value this card is about: valid JSON, and the column holds the object
#: docs/03 declares for it, so nothing in the set has a reason to refuse.
#: `cards.service.flag` could never have written it — that is the write-side half below.
_STANDS = '{"needs_human": "yes"}'

#: The same key with the kind that write would have stored: the green direction, which
#: proves the reads below reach the value instead of shrugging at the column.
_WELL_FORMED = '{"needs_human": true}'

#: A column whose outer kind is not the declared kind, and text that is not JSON at all:
#: the two halves `MALFORMED_COLUMN` has always answered, kept here as the boundary this
#: card's pin sits against (docs/06 06-conventions; the kind half is KBN-56's).
_NOT_OBJECT = "[]"
_BAD_TEXT = "{needs_human: true"

#: One statement, named by what it damages, keyed by card **key**: the exact-row reads
#: parse `flags`, so a damaged row cannot be looked up through `get_card_raw` to learn
#: its id — the shape `tests/test_column_kind_shape.py` settled for the same reason.
_DAMAGE = sa.text(
    "update cards set flags = :value where id = (select id from cards where key = :card)"
)


def _plant(key: str, value: str) -> None:
    """Put `value` into one card's `flags`, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE, {"value": value, "card": key})

    asyncio.run(write())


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


def _door_ok(answer: dict, tool: str) -> dict:
    """A door answer that had to succeed, failed loudly if it answered a refusal."""

    assert "error" not in answer, f"{tool} refused where a read was due to answer: {answer}"
    return answer


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _terminal_ok(code: int, body: Any, err: str, verb: str) -> Any:
    """A terminal call that had to answer, with the refusal named in the failure."""

    assert code == 0, f"{verb} was refused where a read was due to answer: {err}"
    assert not err.strip(), f"{verb} printed a refusal body over a stored value: {err}"
    return body


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over a stored column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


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


def _stage(call, key: str) -> str:
    """One card's stage, read off the payload view (`CARD <key> [stage] …`, docs/04)."""

    code, body, err = call(["card", "show", key, "--payload"])
    assert code == 0, f"the payload view refused a card whose flags it never renders: {err}"
    first = str(body["payload"]).splitlines()[0]
    assert first.startswith(f"CARD {key} ["), f"the payload does not open with the card: {first}"
    return first.split("[", 1)[1].split("]", 1)[0]


def _shown_flags(call, key: str) -> Any:
    """The `flags` the terminal's compact `card show` prints: the service parse's output,
    never the stored text (docs/06 06-conventions, KBN-46)."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the terminal refused to read back a column it can read: {err}"
    return body["flags"]


def _raw_flags(token: str, key: str) -> Any:
    """The same column through the door's exact-row read: one stored value, two doors."""

    answer = _door_ok(_call(token, "get_card_raw", {"card_key": key}), "get_card_raw")
    return answer["flags"]


def _cli_list(call, **filters: str) -> tuple[int, Any, str]:
    """`card list` at the terminal, one value per filter, not repeatable."""

    argv = ["card", "list", "--project", "kaban"]
    for name, value in filters.items():
        argv += [f"--{name.replace('_', '-')}", value]
    return call(argv)


def _printed(payload: Any) -> list[dict[str, Any]]:
    """The rows the terminal printed (`card list` prints a bare array, unlike the door)."""

    assert isinstance(payload, list), f"`card list` printed {payload!r}, not a row array"
    return [dict(row) for row in payload]


def _door_list(token: str, **filters: Any) -> dict:
    """`list_cards` through the MCP door; `limit` is required at that door."""

    return _call(token, "list_cards", {"project": "kaban", "limit": 50, **filters})


def _keys(rows: list[dict[str, Any]]) -> list[str]:
    """The keys of one listing, sorted, so two doors can be compared to each other."""

    return sorted(str(row["key"]) for row in rows)


def test_the_claim_consult_reads_a_wrong_kind_flag_value_as_it_stands(played, call) -> None:
    """Acceptance `a2`, claim half: the consult never refuses a wrong **value kind**.

    A `ready` card whose `flags` holds `{"needs_human": "yes"}`. The claim path runs
    `parse_column("flags", …)` and then asks `flags.get("needs_human") is True`
    (`attempts.service.claim`): the parse clears the column, the guard reads the string,
    finds it is not `True`, and the agent gets the lease. At the terminal and at the
    door, each on a card of its own so no live lease stands in the second door's way —
    and each answer checked for the refusal that is **not** there: no
    `MALFORMED_COLUMN` body, no traceback, no crash.

    The green direction runs on one card both doors can be refused on (a refusal writes
    no lease): a stored `{"needs_human": true}` answers the agent
    `ILLEGAL_MOVE {flag: needs_human}` with byte-identical bodies at both doors, and the
    human still takes the card. Without that half, "not refused" would be
    indistinguishable from a guard that stopped reading the value at all.
    """

    _agent(call, "clara", 1)
    second = _agent(call, "dan", 1)

    at_terminal = _card(call, "a flag value the write path could never have stored")
    _to_ready(call, at_terminal)
    _plant(at_terminal, _STANDS)
    code, body, err = call(["attempt", "claim", at_terminal, "--actor", "clara"])
    _terminal_ok(code, body, err, "attempt claim")
    stage = _stage(call, at_terminal)
    assert stage == "in_progress", f"the claim that was due to pass did not move the card: {stage}"

    at_door = _card(call, "the same stored bytes, reached through the MCP door")
    _to_ready(call, at_door)
    _plant(at_door, _STANDS)
    answered = _door_ok(_call(second, "claim_task", {"card_key": at_door}), "claim_task")
    assert answered["key"] == at_door, f"the door claimed another card: {answered}"
    assert answered["stage"] == "in_progress", f"the door claim did not take the card: {answered}"

    refused = _card(call, "a well-formed needs_human, the direction that must still refuse")
    _to_ready(call, refused)
    _plant(refused, _WELL_FORMED)
    terminal_body = _terminal_error(call(["attempt", "claim", refused, "--actor", "clara"])[2])
    door_body = _door_error(_call(second, "claim_task", {"card_key": refused}))
    assert terminal_body == door_body, (
        f"the two doors answer one guard differently:\n{terminal_body}\n{door_body}"
    )
    assert terminal_body["code"] == "ILLEGAL_MOVE", (
        f"the needs_human guard stopped answering: {terminal_body}"
    )
    assert terminal_body["details"] == {"flag": "needs_human"}, (
        f"the guard's `details` changed shape: {terminal_body}"
    )

    code, body, err = call(["attempt", "claim", refused, "--actor", "llipox"])
    _terminal_ok(code, body, err, "human attempt claim")
    assert _stage(call, refused) == "in_progress", "a well-formed flag now blocks the human too"


def test_the_flag_consult_reads_a_wrong_kind_value_and_writes_around_it(played, call) -> None:
    """Acceptance `a2`, flag half: the consult reads the string and re-stores it.

    `cards.service.flag` parses the column it is about to rewrite, merges what the ask
    carried and writes the map back sorted. Over a stored `needs_human` of `"yes"` the
    ask therefore **succeeds**, and the string no verb could write is still in the
    column afterwards — carried, not repaired, not dropped, not refused by name. Read
    back at both doors, since one stored value must not mean two things.

    Then the write-side authority the ruling names, run as a call: asked the same bad
    value directly, the door answers `ILLEGAL_MOVE "flag needs_human is a boolean"`, and
    the column is exactly what it was — a refusal stores nothing.
    """

    token = str(played["tokens"]["kaban"])
    key = _card(call, "a flag ask over a value no verb could store")
    _plant(key, _STANDS)

    answer = _door_ok(
        _call(token, "flag_card", {"card_key": key, "set": {"risk": "high"}}), "flag_card"
    )
    assert answer["key"] == key
    assert answer["flags"] == {"needs_human": "yes", "risk": "high"}, (
        f"the flag ask did not carry the stored value through: {answer}"
    )

    at_door = _raw_flags(token, key)
    at_terminal = _shown_flags(call, key)
    assert at_door == at_terminal == {"needs_human": "yes", "risk": "high"}, (
        f"a carried value read back differently: door {at_door}, terminal {at_terminal}"
    )

    refused = _door_error(
        _call(token, "flag_card", {"card_key": key, "set": {"needs_human": "yes"}})
    )
    assert refused["code"] == "ILLEGAL_MOVE", (
        f"the write side stopped answering for a flag value: {refused}"
    )
    assert refused["message"] == "flag needs_human is a boolean", (
        f"the write-side message changed: {refused}"
    )
    assert _raw_flags(token, key) == {"needs_human": "yes", "risk": "high"}, (
        "a refused flag write stored something"
    )


def test_a_flag_listing_reads_a_wrong_kind_value_and_refuses_a_wrong_kind_column(
    played, call
) -> None:
    """Acceptance `a2`, scan half: a `flag` filter includes the card, and a damaged
    column still refuses the whole listing with the same `details`.

    `cards.service.list_stage` consults `flags` per row and asks
    `(scan.parse("flags", …) or {}).get(flag)` — truthiness, not `is True`. So a stored
    `{"needs_human": "yes"}` is **in** the escalation listing, beside the well-formed
    card, at both doors, and the two doors are compared to each other over one board.

    Then the same filter over two more cards whose `flags` column is the wrong *outer*
    kind (`[]`) or is not JSON at all: the scan refuses as a whole (KBN-50), naming both
    pairs in `details.malformed` with `count` their number, at either door, alike. The
    new pin and the old half run in one test because the difference between them is the
    whole of this card: an object holding a value the write disowns is read, a column
    that is not the declared kind is refused.

    Re-planting well-formed `flags` on those two cards answers the listing again, which
    is the proof that the refusal was about the column and not about the ask.
    """

    token = str(played["tokens"]["kaban"])
    standing = _card(call, "an escalation flag stored as a string")
    well_formed = _card(call, "an escalation flag stored as a boolean")
    for key, value in ((standing, _STANDS), (well_formed, _WELL_FORMED)):
        _to_ready(call, key)
        _plant(key, value)

    code, printed, err = _cli_list(call, stage="ready", flag="needs_human", limit="50")
    _terminal_ok(code, printed, err, "card list --flag needs_human")
    seen_terminal = _keys(_printed(printed))
    assert standing in seen_terminal, (
        f"a filtered listing stopped reading a value it used to include: {seen_terminal}"
    )
    assert well_formed in seen_terminal, (
        f"the well-formed flag fell out of the listing: {seen_terminal}"
    )

    at_door = _door_ok(_door_list(token, stage="ready", flag="needs_human"), "list_cards")
    seen_door = _keys([dict(row) for row in at_door["cards"]])
    assert seen_door == seen_terminal, (
        f"the doors answer one listing differently:\n{seen_door}\n{seen_terminal}"
    )

    not_object = _card(call, "a ready card whose flags is not an object")
    bad_text = _card(call, "a ready card whose flags is not JSON")
    for key, value in ((not_object, _NOT_OBJECT), (bad_text, _BAD_TEXT)):
        _to_ready(call, key)
        _plant(key, value)

    expected = {
        "malformed": [
            {"card": card, "column": "flags"} for card in sorted((not_object, bad_text))
        ],
        "count": 2,
    }
    damaged = _cli_list(call, stage="ready", flag="needs_human", limit="50")
    terminal_body = _terminal_error(damaged[2])
    door_body = _door_error(_door_list(token, stage="ready", flag="needs_human"))
    assert terminal_body == door_body, (
        f"the doors answer one damaged board differently:\n{terminal_body}\n{door_body}"
    )
    assert terminal_body["code"] == "MALFORMED_COLUMN", (
        f"a scan stopped refusing a damaged column: {terminal_body}"
    )
    assert terminal_body["details"] == expected, (
        f"the scan's `details` changed shape: {terminal_body}"
    )

    for key in (not_object, bad_text):
        _plant(key, _WELL_FORMED)
    code, printed, err = _cli_list(call, stage="ready", flag="needs_human", limit="50")
    answered = _keys(_printed(_terminal_ok(code, printed, err, "card list --flag needs_human")))
    assert answered == sorted((standing, well_formed, not_object, bad_text)), (
        f"the listing did not answer again once every column read: {answered}"
    )


def test_a_flags_column_that_is_not_an_object_still_refuses_by_name(played, call) -> None:
    """The boundary this card's pin sits against: outer-kind damage answers the code.

    `{"needs_human": "yes"}` is read as it stands; `[]` and unparseable text are not.
    Both consults — the claim (`attempts.service.claim`, level 1 agent) and the flag ask
    (`cards.service.flag`) — answer `MALFORMED_COLUMN` carrying exactly the pair they
    carried before this card, `card` (the key the caller typed) and `column`; and at the
    claim they answer it at both doors with identical bodies.

    Pinned here as well as in `tests/test_column_kind_shape.py` because the ruling asks
    for the pair inside these tests: the new absence of a refusal is only meaningful
    beside an old one that still works.
    """

    token = str(played["tokens"]["kaban"])
    agent = _agent(call, "eira", 1)

    for value in (_NOT_OBJECT, _BAD_TEXT):
        ready_card = _card(call, "a claim over a column that is not the declared kind")
        _to_ready(call, ready_card)
        _plant(ready_card, value)

        at_terminal = _terminal_error(call(["attempt", "claim", ready_card, "--actor", "eira"])[2])
        at_door = _door_error(_call(agent, "claim_task", {"card_key": ready_card}))
        assert at_terminal == at_door, (
            f"the two doors answer one consult differently:\n{at_terminal}\n{at_door}"
        )
        assert at_terminal["code"] == "MALFORMED_COLUMN", (
            f"the claim consult stopped refusing a damaged column: {at_terminal}"
        )
        assert at_terminal["details"] == {"card": ready_card, "column": "flags"}, (
            f"the consult's `details` changed shape: {at_terminal}"
        )

        flag_card_ask = _card(call, "a flag ask over a column that is not the declared kind")
        _plant(flag_card_ask, value)
        refused = _door_error(
            _call(token, "flag_card", {"card_key": flag_card_ask, "set": {"risk": "low"}})
        )
        assert refused["code"] == "MALFORMED_COLUMN", (
            f"the flag consult stopped refusing a damaged column: {refused}"
        )
        assert refused["details"] == {"card": flag_card_ask, "column": "flags"}, (
            f"the consult's `details` changed shape: {refused}"
        )
