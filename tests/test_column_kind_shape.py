"""KBN-56: a stored column holding the wrong **JSON kind** answers `MALFORMED_COLUMN`.

`docs/03` says what these two columns hold — `flags` an object, `labels` an array of
strings — and until this card `docs/06` described the refusal set as text that "does not
parse". A `flags` column storing `[]` therefore sat in a hole: it parsed, so no guard
fired, and every ask that reaches it got an answer built out of a value the board cannot
read. `flag_card` would have had no flag map to add to; the `done` gate would have read
an object as "not a spike" and refused a research card for the ledger's reason; a queue
pick would have read no `needs_human` out of an array and handed the card to an agent.
The ruling on this card is that this is **one fact and one code**, so the second half
joined the first: `COLUMN_SHAPES` in `cards/columns.py` declares the shape once, and
`parse_column` (the consults) and `ScanColumns.parse` (the scans) apply it. Nothing in a
service, a repo or a transport tests a kind — which is what the comparisons below prove,
since the same damaged row answers the same body through two transports and through
three different asks.

What this file pins:

* **the three asks the card names** — `flag_card` over a `flags` holding `[]`, the `done`
  gate's `spike` question over a `labels` holding `{}`, and the queue pick over a `ready`
  card whose `flags` hold `[]`;
* **the sentences name the kind found** (`an array`, `an object`, `a string`, `a number`,
  `a boolean`, `null`, `an array holding a number`) next to the shape docs/03 declares,
  and the unparseable sentence stayed byte-for-byte what KBN-46 wrote — the scan keeps
  one sentence naming both halves at once, and mixed damage (a wrong kind and undecodable
  text) comes back as **one** refusal carrying every pair, in one `details`, unaffected by
  a `limit` cut;
* **the KBN-61 order still answers over a wrong kind** — the holder's re-claim gets its
  own lease back, the second caller gets `ALREADY_CLAIMED`, and only the fresh claim that
  would open a lease is refused;
* **the green direction** — `flags` `{}` and `labels` `[]` / `["a"]` still answer at both
  doors, the payload view still renders the four list columns, a well-formed flag is set
  and read back, and the queue still picks;
* **the table is narrow on purpose** — a wrong-kind `acceptance` still answers KBN-46's
  read guard in its own words (not this card's), the `review_queue` gate over a wrong-kind
  `verification` is the same, and the exact view of a column this table does not name
  echoes the object it read;
* **one open question, pinned as open** — no `attempts` column is declared, so a
  wrong-kind `verification_results` is echoed by both doors and refused by nothing.

Damage is stored bytes, planted the way the earlier damage files plant it: one named
`sa.text` statement per column, never composed, keyed by the card `key` the board speaks
(the id is unusable here, because a wrong-kind column makes the exact view refuse its own
row). Every read-back of board state is a board verb — `card show`, `card show --payload`,
`card list`, `card next`, `attempt history`, `attempt current`, `events show`,
`get_card_raw`, `get_attempts` — never a SELECT. The two doors run through one board and
their bodies are compared **to each other**: `flag_card` has no terminal sibling (the CLI
grammar has no flag verb), so that ask is pinned as the door's refusal against the
terminal's refusal of the same damaged column through the same service call. Everything is
synchronous: the CLI verbs run their own event loop, so door calls are wrapped, not awaited.
"""

import asyncio
import json
from typing import Any

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from kabanai.modules.cards.columns import COLUMN_SHAPES
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The docs/04 label whose card's `done` gate reads `labels` (docs/02, docs/04).
SPIKE = "spike"
#: the branch namespace docs/07 gives this project's cards (`git.branch_prefix` + key).
BRANCH_SUFFIX = "-kind"

#: The project these tests build on: the one the `played` fixture owns.
_PROJECT = "kaban"

#: One named statement per column this file damages, spelled out rather than composed,
#: exactly as the earlier damage files write it: the guard is proven against the store, not
#: against a mocked row. Each is keyed by the card's own `key` rather than its internal id,
#: as `tests/test_infra_fix_scan_guard.py` keys it — a wrong-kind column makes the exact
#: view refuse that row, so the id is not available to a file that has to damage a column
#: it already damaged.
_DAMAGE_FLAGS = sa.text(
    "update cards set flags = :value where id = (select id from cards where key = :card)"
)
_DAMAGE_LABELS = sa.text(
    "update cards set labels = :value where id = (select id from cards where key = :card)"
)
_DAMAGE_ACCEPTANCE = sa.text(
    "update cards set acceptance = :value where id = (select id from cards where key = :card)"
)
_DAMAGE_VERIFICATION = sa.text(
    "update cards set verification = :value where id = (select id from cards where key = :card)"
)
_DAMAGE = {
    "flags": _DAMAGE_FLAGS,
    "labels": _DAMAGE_LABELS,
    "acceptance": _DAMAGE_ACCEPTANCE,
    "verification": _DAMAGE_VERIFICATION,
}

#: The column an attempt owns, keyed by the attempt id the claim handed out — the only
#: table this card leaves alone, and this file says so by pinning what it still answers.
_ATTEMPT_PLANT = sa.text("update attempts set verification_results = :value where id = :attempt")

#: Well-formed JSON of the wrong kind: `flags` is an object and `labels` an array of
#: strings per docs/03, so `[]` in one and `{}` in the other are unreadable without being
#: unparseable — the whole of this card's damage, and none of it text that will not parse.
_FLAGS_ARRAY = "[]"
_LABELS_OBJECT = "{}"
#: an array whose item is a number: still an array, and what is broken is inside it.
_LABELS_NUMBER = '["translation", 7]'
#: The half KBN-46 already refused, kept here so one refusal is shown naming both halves.
_UNPARSEABLE = "translation, infra"

#: The command a gate card declares, and the verdict the close reports about it.
_DECLARED = "gate"
_REPORT = f"{_DECLARED}|ok|three passed"

_SUMMARY = "the runner has no network, so every gate dies before it runs"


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
    """The success body a door call answered, and a loud fail over any refusal."""

    if "error" in answer:
        raise AssertionError(f"the door refused an ask it should answer: {answer}")
    return dict(answer)


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it.

    Parsing is the assertion: a `JSONDecodeError` out of the parse is not a refusal body,
    so a call that let one reach the terminal fails here instead of comparing nothing.
    """

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over a wrong-kind column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _poison(key: str, column: str, value: str) -> None:
    """Store well-formed JSON of the wrong kind in one column, past every verb."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE[column], {"value": value, "card": key})

    asyncio.run(write())


def _store(attempt: str, text: str) -> None:
    """One stored write into one attempt's `verification_results`, past every verb."""

    async def run() -> None:
        async with transaction() as conn:
            await conn.execute(_ATTEMPT_PLANT, {"value": text, "attempt": attempt})

    asyncio.run(run())


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", _PROJECT, "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", _PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(
    call,
    title: str,
    *,
    label: str | None = None,
    list_columns: bool = False,
    verification: bool = False,
) -> str:
    """One card, created the way a human creates one, optionally carrying the docs/03 shapes.

    `list_columns` writes the three columns the payload renders in the shape docs/03 gives
    them, which is what makes a read that refuses to render them a meaningful ask;
    `verification` declares the one command the `review_queue` gate will ask about.
    """

    argv = ["card", "add", "--project", _PROJECT, "--actor", "llipox", "--title", title]
    if label is not None:
        argv += ["--label", label]
    if list_columns:
        argv += [
            "--pointer",
            "docs/06-mcp-api.md|the refusal set",
            "--acceptance",
            "a1|the wrong kind answers by name|test",
            "--verification",
            f"{_DECLARED}|the payload renders this",
        ]
    if verification:
        argv += ["--verification", f"{_DECLARED}|the card's own gate"]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before it joins the ready queue (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _walk_to_review(call, key: str) -> None:
    """The card one legal move from `done`: the whole docs/02 walk, no shortcut.

    Shaped, cleared, worked under a lease, closed honestly, queued for review, then taken
    into review by a maintainer who did not produce the attempt. A card parked anywhere
    earlier would let the stage machine, not the column, be the thing that refused.
    """

    _to_ready(call, key)
    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the claim that owns the ready -> in_progress entry: {err}"
    attempt = str(body["attempt"])
    code, _body, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the board refused the honest close: {err}"
    for stage, actor, reason in (
        ("review_queue", "llipox", "the research is written up"),
        ("in_review", "nadia", "a maintainer who did not produce it read the research"),
    ):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", actor, "--reason", reason]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _claim(call, key: str, actor: str) -> str:
    """The lease one actor takes over one `ready` card: the attempt id it opened.

    The claim is left **open** here on purpose: an `env` debrief is made from a card under
    a live lease, so the escalation this file asks about is reached the way an agent stuck
    on the board reaches it.
    """

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim: {err}"
    return str(body["attempt"])


def _work_closed(call, key: str, actor: str, *, report: bool = False) -> str:
    """Claim and honestly close one card from the terminal; the attempt id it produced.

    `report` is what makes the `review_queue` gate a real ask: the attempt reports the
    verdict of the one command the card declares, so a gate that refuses afterwards is
    refusing the column, not an unfinished verdict.
    """

    attempt = _claim(call, key, actor)
    argv = ["attempt", "complete", attempt, "--outcome", "success"]
    if report:
        argv += ["--verification", _REPORT]
    code, _body, err = call(argv)
    assert code == 0, f"the board refused the close: {err}"
    return attempt


def _payload(call, key: str) -> str:
    """The agent payload: a read that never parses `flags`, and does render the three
    list columns through the guard KBN-46 wrote for them (`_list_column`)."""

    code, body, err = call(["card", "show", key, "--payload"])
    assert code == 0, f"the payload view refused a column it never renders: {err}"
    assert isinstance(body.get("payload"), str), f"no payload text came back: {body}"
    return str(body["payload"])


def _stage(call, key: str) -> str:
    """The stage of a card whose compact `card show` refuses, read off the payload's own
    first line (`CARD <key> [<stage>] …`, docs/04) instead of the database."""

    first = _payload(call, key).splitlines()[0]
    assert first.startswith(f"CARD {key} ["), f"the payload does not open with the card: {first}"
    return first.split("[", 1)[1].split("]", 1)[0]


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", _PROJECT])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _attempts_for(call, key: str) -> list:
    """Every attempt row this board can name for one card: the terminal's `attempt
    history`, which is the door's `get_attempts` rows (docs/06)."""

    code, rows, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the board refused its own history: {err}"
    assert isinstance(rows, list), f"`attempt history` printed {rows!r}, not a row array"
    return list(rows)


def _lease_for(call, actor: str) -> Any:
    """The live lease one actor holds, through `attempt current`."""

    code, lease, err = call(["attempt", "current", "--project", _PROJECT, "--actor", actor])
    assert code == 0, f"the board refused its own lease read: {err}"
    return lease


def _listing(call, **filters: Any) -> list[dict]:
    """`card list` at the terminal: the bare row array it prints (docs/04)."""

    argv = ["card", "list", "--project", _PROJECT]
    for name, value in filters.items():
        argv += [f"--{name}", str(value)]
    code, rows, err = call(argv)
    assert code == 0, f"the listing refused where it should answer: {err}"
    assert isinstance(rows, list), f"`card list` printed {rows!r}, not a row array"
    return [dict(row) for row in rows]


def _door_list(token: str, **filters: Any) -> list[dict]:
    """`list_cards` at the door: its entries, answered (docs/06)."""

    body = _door_ok(_call(token, "list_cards", {"project": _PROJECT, "limit": 50, **filters}))
    return [dict(row) for row in body["cards"]]


def test_a_flag_ask_over_a_flags_array_refuses_by_name(played, call) -> None:
    """A1, ask one: `flags` holding `[]` is as unreadable to `flag_card` as bad text.

    `flag_card` is a read-modify-write: it opens the column to add to it, so there is no
    version of this ask that skips the read. An array parses, so until this card the ask
    reached the merge with no map to merge into — the two answers that used to follow were
    a `TypeError` out of the service, and treating the array as *no flags set* and writing
    the asked flag over a value the board could not read. Both are refused here.

    The pair in `details` is unchanged from KBN-46 and KBN-49 — `card`, `column` — and only
    the sentence differs, naming the kind it found. `flag_card` has no terminal sibling, so
    the door's flag refusal is compared against the terminal's refusal of the **same
    damaged column** through the same service call: equal bodies are the evidence that the
    guard sits in the parse and that a door this board grows later answers the same body.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a card whose flags column holds an array")
    _to_ready(call, key)
    _poison(key, "flags", _FLAGS_ARRAY)
    feed = _feed(call)

    at_door = _door_error(_call(human, "flag_card", {"card_key": key, "set": {"risk": "high"}}))
    assert at_door["code"] == "MALFORMED_COLUMN", (
        f"the flag ask read a wrong-kind column as an answer: {at_door}"
    )
    assert at_door["details"] == {"card": key, "column": "flags"}, at_door
    assert "parses to an array" in str(at_door["message"]), at_door
    assert "JSON object docs/03 declares for it" in str(at_door["message"]), (
        f"the refusal did not name the shape docs/03 declares: {at_door}"
    )

    code, body, err = call(["card", "show", key])
    assert code != 0, f"the compact projection answered a wrong-kind column: {body}"
    assert body == {}, f"a refused read printed a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal == at_door, (
        f"one damaged column answered differently through the two doors:\n{at_terminal}\n{at_door}"
    )

    # Nothing of the refused ask landed, and the damage still stands: the feed gained no
    # `card.flagged` row, and the next read answers the pair for the same column.
    assert _feed(call) == feed, "a refused flag touched the feed"
    after = _terminal_error(call(["card", "show", key])[2])
    assert after == at_door, f"the refused flag ask changed the row it refused: {after}"


def test_the_done_gate_refuses_labels_holding_an_object_by_name(played, call) -> None:
    """A1, ask two: the `spike` exemption cannot be decided from a value the wrong shape.

    A `spike` card walked all the way to `in_review` with no branch row, so the ledger
    hands the `done` gate nothing merged and the `labels` column is the only road. That
    column holds `{}` — well-formed JSON, the wrong kind — and reading it as *not a spike*
    is the answer this card forbids: it would have refused the move with the ledger's
    message ("no merged branch"), which is false about this card, and settled a card's fate
    on a value the board never read. The `ILLEGAL_MOVE` road is refused as well.

    Then the repair the docs promise for a column a door can write: `labels` is editable, a
    replacement writes no reading of the value it overwrites, and one well-formed edit turns
    the same move from a refusal into a close.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "can a gate decide a spike from an object", label=SPIKE)
    _walk_to_review(call, key)
    _poison(key, "labels", _LABELS_OBJECT)
    feed = _feed(call)

    code, _body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "finished"]
    )
    assert code != 0, "a card closed over a labels column of the wrong kind"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the done gate answered the wrong kind without a name: {at_terminal}"
    )
    assert at_terminal["details"] == {"card": key, "column": "labels"}, at_terminal
    assert "parses to an object" in str(at_terminal["message"]), at_terminal
    assert "array of strings" in str(at_terminal["message"]), at_terminal
    assert "legal" not in at_terminal, (
        f"the refusal named stages, which is the answer this card forbids: {at_terminal}"
    )

    at_door = _door_error(
        _call(human, "move_stage", {"card_key": key, "to": "done", "reason": "finished"})
    )
    assert at_door == at_terminal, (
        f"the two doors answer one wrong-kind gate differently:\n{at_door}\n{at_terminal}"
    )

    assert _stage(call, key) == "in_review", "the refused move moved the card"
    assert _feed(call) == feed, "a refused stage move wrote a feed row"

    code, body, err = call(["card", "update", key, "--actor", "llipox", "--label", SPIKE])
    assert code == 0, f"the repair of the wrong-kind column was refused: {err}"
    assert body["fields"] == ["labels"], body

    code, _body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "finished"]
    )
    assert code == 0, f"the repaired card could not be closed: {err}"
    assert _stage(call, key) == "done", "the card answered done without moving"


def test_a_merged_report_closes_the_spike_whose_labels_hold_an_object(played, call) -> None:
    """The parse is still inside the condition: the ledger answers before the kind is read.

    KBN-49's ordering survives the widening, and this is the test that keeps it honest:
    with a `merged` report on the branch the card points at, the `spike` question is never
    asked, so a `labels` column holding `{}` stands in nobody's way. Hoisting the guard
    above the ledger read — the obvious "tidy" move — would refuse this card, which is a
    card the ledger already calls closed work.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "does the gate need the label when the ledger answered", label=SPIKE)
    branch = f"kaban/{key}{BRANCH_SUFFIX}"
    _walk_to_review(call, key)
    code, _body, err = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0, f"the board refused the link: {err}"
    code, _body, err = call(
        ["branch", "report", key, branch, "merged", "1a2b3c4", "--actor", "llipox"]
    )
    assert code == 0, f"the board refused the report: {err}"
    _poison(key, "labels", _LABELS_OBJECT)
    feed = _feed(call)

    # The widening reaches the asks that *consult* the column and nothing else: an
    # unfiltered listing projects compact rows and parses no JSON column at all (docs/06
    # `list_cards`, KBN-50), so this card is still listed while its `labels` hold `{}`.
    assert key in [str(row["key"]) for row in _door_list(human)], (
        "a wrong-kind labels column refused a listing that parses no JSON column"
    )

    code, _body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "merged"]
    )
    assert code == 0, (
        "the gate asked its label question although the ledger already answered: "
        f"{err or code}"
    )
    assert _stage(call, key) == "done", "the card answered done without moving"
    assert _feed(call) != feed, "the move the board made wrote no feed row"


def test_a_queue_pick_refuses_a_ready_card_whose_flags_hold_an_array(played, call) -> None:
    """A1, ask three: the queue answers the scan, never `NO_TASK` and never a partial pick.

    One `ready` card whose `flags` hold `[]`, and a second `ready` card the queue could
    have picked. An unreadable row cannot be skipped here: `pickable` consults `flags` to
    drop `needs_human` cards, so a pick that handed back the readable card would be
    claiming the board has nothing broken in it. And `NO_TASK` is a claim about the board,
    which a scan that refused to read its rows cannot make.

    The refusal carries the scan's shape (`malformed` pairs and `count`), not a consult's
    pair, at both doors, and it wrote nothing: the readable card has no attempt row, the
    agent holds no lease, the damaged card keeps `ready`, and the feed gained no row.
    """

    bot = _agent(call, "pickbot", 2)
    damaged = _card(call, "a ready card whose flags hold an array")
    _to_ready(call, damaged)
    _poison(damaged, "flags", _FLAGS_ARRAY)
    readable = _card(call, "a ready card the queue could otherwise pick")
    _to_ready(call, readable)
    feed = _feed(call)

    code, body, err = call(["card", "next", "--project", _PROJECT, "--actor", "pickbot"])
    assert code != 0, f"the queue picked around a wrong-kind column: {body}"
    assert body == {}, f"a refused pick printed a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the queue answered the wrong kind without a name: {at_terminal}"
    )
    assert "will not parse, or text that parses into the wrong kind" in str(
        at_terminal["message"]
    ), f"the scan's sentence did not name both halves: {at_terminal}"
    assert at_terminal["details"] == {
        "malformed": [{"card": damaged, "column": "flags"}],
        "count": 1,
    }, at_terminal

    at_door = _door_error(_call(bot, "next_task", {"project": _PROJECT}))
    assert at_door == at_terminal, (
        f"the two doors answered one wrong-kind queue differently:\n{at_door}\n{at_terminal}"
    )

    assert _attempts_for(call, readable) == [], "the queue opened an attempt around the damage"
    assert _lease_for(call, "pickbot") == {"lease": None}, "a refused pick left a lease"
    assert _stage(call, damaged) == "ready", "the refused pick moved the damaged card"
    assert _feed(call) == feed, "a refused pick touched the feed"


def test_one_listing_refusal_names_wrong_kind_and_undecodable_text_together(
    played, call
) -> None:
    """A3: the two halves of the trigger are one answer, and one refusal names every row.

    Three `labels` of one project are unreadable — one holds `{}`, one holds an array with
    a number in it, one holds text that will not parse — and a fourth card holds `[]` in its
    `flags`. That fourth card carries the label the ask filters on, which is what makes the
    ask reach **both** columns: the label vocabulary read reaches every row of the named
    project, while the `flag` consult runs over the rows the label filter left (docs/06
    `list_cards`, KBN-50), so a card the label filter already dropped never has its flags
    parsed. The refusal is complete about the rows this scan reached, not about every
    damaged row in the project — the reading KBN-59 ruled and `docs/06` records.

    One `card list` answers **one** refusal naming all four pairs, `count` beside them,
    sorted by card key then column, and a `--limit 1` cut answers the same body: the scan
    runs over every row before any cut, so damage outranks the cut — KBN-50's rule, which
    this widening had to leave standing for a row that is unreadable for the new reason as
    much as for the old one.

    No partial answer stands beside the refusal, and no second code appears: the same
    damaged rows through the door's `list_cards` answer this same body.
    """

    human = str(played["tokens"][_PROJECT])
    first = _card(call, "labels holding an object")
    _to_ready(call, first)
    _poison(first, "labels", _LABELS_OBJECT)
    second = _card(call, "labels holding a number item")
    _to_ready(call, second)
    _poison(second, "labels", _LABELS_NUMBER)
    third = _card(call, "labels holding text that will not parse")
    _to_ready(call, third)
    _poison(third, "labels", _UNPARSEABLE)
    # Well-formed `labels` carrying the filtered name, and a `flags` column holding `[]`:
    # the one card this ask reaches through both of its filters.
    fourth = _card(call, "flags holding an array", label="translation")
    _to_ready(call, fourth)
    _poison(fourth, "flags", _FLAGS_ARRAY)

    pairs = sorted(
        [
            (first, "labels"),
            (second, "labels"),
            (third, "labels"),
            (fourth, "flags"),
        ]
    )
    expected = {
        "malformed": [{"card": key, "column": column} for key, column in pairs],
        "count": 4,
    }

    code, body, err = call(
        ["card", "list", "--project", _PROJECT, "--label", "translation", "--flag", "risk"]
    )
    assert code != 0, f"the listing answered over wrong-kind rows: {body}"
    assert body == {}, f"a refused listing printed rows anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", at_terminal
    assert at_terminal["details"] == expected, (
        f"one refusal did not name every row the scan read, in docs/06's order: {at_terminal}"
    )
    assert "will not parse, or text that parses into the wrong kind" in str(
        at_terminal["message"]
    ), at_terminal

    cut = _terminal_error(
        call(
            [
                "card",
                "list",
                "--project",
                _PROJECT,
                "--label",
                "translation",
                "--flag",
                "risk",
                "--limit",
                "1",
            ]
        )[2]
    )
    at_door = _door_error(
        _call(
            human,
            "list_cards",
            {"project": _PROJECT, "label": "translation", "flag": "risk", "limit": 50},
        )
    )
    assert cut == at_terminal == at_door, (
        f"the radius of the refusal changed with the cut or the door:\n{cut}\n{at_door}"
    )


def test_the_holder_reclaims_a_card_whose_flags_hold_an_array(played, call) -> None:
    """The KBN-61 order over a wrong kind: the lease answers before the column is read.

    The ruling KBN-61 pinned is about which read happens first, so it has to survive this
    widening rather than be re-pinned for one kind of damage only. A card its holder is
    working gets **that same lease** back at both doors once its `flags` hold `[]` — same
    attempt row, same expiry, no second insert, no new feed row — and the second caller of
    that card gets `ALREADY_CLAIMED` naming the holder, not `MALFORMED_COLUMN`, because the
    lease answers never reach a column.
    """

    human = str(played["tokens"][_PROJECT])
    second = _agent(call, "secondkind", 2)
    key = _card(call, "a card its holder keeps working over a wrong-kind flags column")
    _to_ready(call, key)
    code, first, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the first claim: {err}"
    board_before = _attempts_for(call, key)
    assert len(board_before) == 1, (
        f"the first claim did not write exactly one attempt: {board_before}"
    )
    lease_before = _lease_for(call, "llipox")
    feed = _feed(call)

    _poison(key, "flags", _FLAGS_ARRAY)

    code, at_terminal, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the re-claim was refused over a column the ruled order never reads: {err}"
    assert at_terminal == first, (
        f"the re-claim did not hand back the same claim answer:\n{at_terminal}\n{first}"
    )
    at_door = _door_ok(_call(human, "claim_task", {"card_key": key}))
    assert at_door == at_terminal, (
        f"the two doors answered one holder's re-claim differently:\n{at_door}\n{at_terminal}"
    )

    assert _attempts_for(call, key) == board_before, "a re-claim wrote a second attempt row"
    assert _lease_for(call, "llipox") == lease_before, "a re-claim moved or replaced the lease"
    assert _stage(call, key) == "in_progress", f"the re-claim moved the card: {key}"
    assert _feed(call) == feed, "a re-claim wrote to the feed"

    loser = _door_error(_call(second, "claim_task", {"card_key": key}))
    assert loser["code"] == "ALREADY_CLAIMED", (
        f"the second caller was answered over the live lease, not ahead of the column: {loser}"
    )
    assert loser["details"] == {
        "assignee": "llipox",
        "expires_at": first["lease_expires_at"],
    }, loser


def test_a_fresh_claim_of_a_wrong_kind_card_refuses_and_writes_nothing(played, call) -> None:
    """The other half of that order: the claim that would *open* a lease is refused.

    Human and agent get the same body at the door, and the terminal's `attempt claim` gets
    it too — one parse behind all three. The refusal writes nothing of its own: no attempt
    row, no lease, the card keeps `ready`, and the feed is byte-identical.
    """

    human = str(played["tokens"][_PROJECT])
    bot = _agent(call, "freshkind", 2)
    key = _card(call, "a ready card nobody holds, whose flags hold an array")
    _to_ready(call, key)
    _poison(key, "flags", _FLAGS_ARRAY)
    feed = _feed(call)

    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code != 0, f"a fresh claim answered over a wrong-kind column: {body}"
    assert body == {}, f"a refused claim answered a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", at_terminal
    assert at_terminal["details"] == {"card": key, "column": "flags"}, at_terminal
    assert "parses to an array" in str(at_terminal["message"]), at_terminal

    at_door_human = _door_error(_call(human, "claim_task", {"card_key": key}))
    at_door_bot = _door_error(_call(bot, "claim_task", {"card_key": key}))
    assert at_door_human == at_door_bot == at_terminal, (
        f"the claim answered human, agent and terminal differently:\n{at_door_human}\n{at_door_bot}"
    )

    assert _attempts_for(call, key) == [], f"a refused claim wrote an attempt row: {key}"
    assert _lease_for(call, "freshkind") == {"lease": None}, "a refused claim left a lease"
    assert _stage(call, key) == "ready", f"the refused claim moved the card: {key}"
    assert _feed(call) == feed, "a refused claim touched the feed"


def test_every_wrong_kind_is_named_with_the_shape_docs_03_declares(played, call) -> None:
    """A3's wording half: the sentence says what it found, in the same place as before.

    Each row stores well-formed JSON of one kind, and the refusal at both doors has to name
    that kind *and* the shape docs/03 gives the column, so a caller holding the file knows
    which hole to fill. `bool` is called a boolean rather than a number on purpose, and an
    array whose item is a number names the item, because that is the fact the caller can act
    on. The unparseable sentence is not here to be re-typed: it stays KBN-46's own, and the
    next test shows both halves refusing in one scan.
    """

    human = str(played["tokens"][_PROJECT])
    cases = [
        ("flags", "[]", "parses to an array", "JSON object"),
        ("flags", "null", "parses to null", "JSON object"),
        ("flags", '"x"', "parses to a string", "JSON object"),
        ("flags", "5", "parses to a number", "JSON object"),
        ("flags", "true", "parses to a boolean", "JSON object"),
        ("labels", "{}", "parses to an object", "JSON array of strings"),
        ("labels", '["a", 7]', "parses to an array holding a number", "JSON array of strings"),
    ]
    for column, stored, found, declared in cases:
        key = _card(call, f"a card storing {stored} in {column}")
        _to_ready(call, key)
        _poison(key, column, stored)

        code, _body, err = call(["card", "show", key])
        assert code != 0, f"{column} holding {stored} answered the compact projection"
        at_terminal = _terminal_error(err)
        at_door = _door_error(_call(human, "get_card_raw", {"card_key": key}))
        assert at_terminal == at_door, (
            f"{column} holding {stored} answered the two doors differently:\n"
            f"{at_terminal}\n{at_door}"
        )
        assert at_terminal["code"] == "MALFORMED_COLUMN", (column, stored, at_terminal)
        assert at_terminal["details"] == {"card": key, "column": column}, (column, stored)
        message = str(at_terminal["message"])
        assert found in message, (column, stored, message)
        assert f"{declared} docs/03 declares for it" in message, (column, stored, message)


def test_a_well_formed_card_answers_every_read_it_always_answered(played, call) -> None:
    """A4: the guard refuses wrong kinds, not the healthy rows beside them.

    A card with the docs/03 shapes stored the way `card add` stores them — `flags` `{}` and
    `labels` `["a"]`, the three list columns well-formed — answers the compact projection
    and the exact view identically, is found by the label filter at both doors, renders its
    `CONTEXT` / `ACCEPTANCE` / `VERIFICATION` lines, takes a flag through `flag_card` and
    reads it back, and is pickable by the queue. Without this, every refusal above could be
    an ask that refuses everything.
    """

    human = str(played["tokens"][_PROJECT])
    _agent(call, "healthybot", 2)
    key = _card(call, "a card holding the shapes docs/03 declares", label="a", list_columns=True)
    _to_ready(call, key)

    code, at_terminal, err = call(["card", "show", key])
    assert code == 0, f"a well-formed card was refused: {err}"
    assert at_terminal["labels"] == ["a"], at_terminal
    assert at_terminal["flags"] == {}, at_terminal

    at_door = _door_ok(_call(human, "get_card_raw", {"card_key": key}))
    assert at_door["labels"] == ["a"], at_door
    assert at_door["flags"] == {}, at_door

    payload = _payload(call, key)
    for line in ("CONTEXT:", "ACCEPTANCE:", "VERIFICATION:"):
        assert line in payload, f"the payload stopped rendering {line}: {payload}"

    flagged = _door_ok(_call(human, "flag_card", {"card_key": key, "set": {"risk": "high"}}))
    assert "error" not in flagged, flagged
    code, shown, err = call(["card", "show", key])
    assert code == 0, f"a well-formed flag stopped answering the projection: {err}"
    assert shown["flags"] == {"risk": "high"}, shown
    assert shown["labels"] == ["a"], shown

    listed = [str(row["key"]) for row in _listing(call, label="a")]
    assert key in listed, f"the label filter lost a well-formed card: {listed}"
    at_door_keys = [str(row["key"]) for row in _door_list(human, label="a")]
    assert key in at_door_keys, f"the door's label filter lost it: {at_door_keys}"

    code, body, err = call(["card", "next", "--project", _PROJECT, "--actor", "healthybot"])
    assert code == 0, f"the queue refused a card holding the shapes it declares: {err}"
    assert str(body["key"]) == key, f"the queue picked an unexpected card: {body}"
    assert _stage(call, key) == "in_progress", "the pick did not move the card it claimed"
    assert _lease_for(call, "healthybot") != {"lease": None}, "the pick left no lease"


def test_an_env_escalation_refuses_over_labels_holding_an_object(played, call) -> None:
    """The third scan (KBN-59) reads the same rows: wrong kind, same refusal, nothing written.

    The `post_debrief` `env` routing looks for an open `infra-fix` card by reading
    `labels`, so a project whose `labels` hold `{}` and an array with a number in it answers
    the escalation with the scan's refusal naming both rows — and none of the debrief
    survives: the attempt stays `leased` and retryable, no `attempt.debriefed` row reaches
    the feed, the card keeps `in_progress`, and no `infra-fix` card was written.
    """

    bot = _agent(call, "envkind", 2)
    subject = _card(call, "the card whose env failure is being reported")
    _to_ready(call, subject)
    first = _card(call, "a card whose labels hold an object")
    _to_ready(call, first)
    _poison(first, "labels", _LABELS_OBJECT)
    second = _card(call, "another card whose labels hold a number item")
    _to_ready(call, second)
    _poison(second, "labels", _LABELS_NUMBER)
    attempt = _claim(call, subject, "envkind")
    feed = _feed(call)
    history = _attempts_for(call, subject)
    lease = _lease_for(call, "envkind")
    keys = [str(row["key"]) for row in _listing(call, limit=50)]
    assert [row["status"] for row in history] == ["leased"], history

    code, body, err = call(
        ["attempt", "debrief", attempt, "--class", "env", "--summary", _SUMMARY]
    )
    assert code != 0, f"the env escalation answered over a wrong-kind column: {body}"
    assert body == {}, f"a refused escalation answered a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", at_terminal
    assert at_terminal["details"] == {
        "malformed": [{"card": first, "column": "labels"}, {"card": second, "column": "labels"}],
        "count": 2,
    }, f"one refusal did not name both rows the lookup read: {at_terminal}"

    at_door = _door_error(
        _call(
            bot,
            "post_debrief",
            {"attempt_id": attempt, "failure_class": "env", "summary": _SUMMARY, "pointers": {}},
        )
    )
    assert at_door == at_terminal, (
        f"the two doors answered one wrong-kind lookup differently:\n{at_door}\n{at_terminal}"
    )

    assert [row["status"] for row in _attempts_for(call, subject)] == ["leased"], (
        "a refused debrief closed the attempt it should have left open"
    )
    assert _lease_for(call, "envkind") == lease, "a refused debrief dropped the live lease"
    assert _feed(call) == feed, "a refused debrief touched the feed"
    assert _stage(call, subject) == "in_progress", "a refused debrief moved the card"
    assert [str(row["key"]) for row in _listing(call, limit=50)] == keys, (
        "a refused debrief wrote an infra-fix card"
    )


def test_the_declaration_names_exactly_the_columns_the_guard_owns() -> None:
    """A2: one table, one place, and exactly the columns docs/03 gives a shape.

    `COLUMN_SHAPES` is the only declaration of the shape a guarded column must hold. It
    covers `flags` and `labels` — KBN-56's widening — and `i18n`, which joined at KBN-82:
    the board projection became the first ask to consult the column's kind, docs/03
    declares its shape (`{lang:{title,description,src_hash,translated_at}}` — an object of
    objects), and docs/06 06-conventions makes every consulting ask refuse the wrong kind.
    `labels` keeps docs/03's own DDL words (`JSON array of strings`) verbatim; `flags` is
    named by the shape its `JSON: {…}` comment states; `i18n` by its `{lang:{…}}` comment.
    A column absent from this table is the next test's business.

    The pin moved from two columns to three at KBN-82 and moved at full strength: the
    set and the shape words below are still exact, so a fourth column joining without
    docs/03 declaring it — or a shape drifting from what docs/03 gives — fails here the
    way it failed when the table named two.
    """

    assert set(COLUMN_SHAPES) == {"flags", "i18n", "labels"}, (
        f"a column joined the declared shape table without docs/03 declaring it: "
        f"{sorted(COLUMN_SHAPES)}"
    )
    assert {name: shape[0] for name, shape in COLUMN_SHAPES.items()} == {
        "flags": "object",
        "i18n": "object",
        "labels": "array of strings",
    }, "the declared shape drifted from what docs/03 gives these columns"


def test_a_column_this_table_does_not_name_keeps_the_guard_that_owns_it(played, call) -> None:
    """A5: the widening did not reach the four list columns, in wording or in radius.

    A wrong-kind `acceptance` still answers the guard KBN-46 wrote for the list columns:
    the payload render's own sentence ("does not hold the shape docs/03 declares for it"),
    not this card's ("parses to an object"), and the same `{card, column}` pair. The
    `review_queue` gate over a wrong-kind `verification` is the same case, because
    `declared_commands` reads that column through the same guard. And the honest
    consequence of a narrow table is pinned too: the exact view of a column this table does
    not name echoes the object it read, because the read that owns the shape is the render,
    not the raw view.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a card whose acceptance column holds an object", list_columns=True)
    _poison(key, "acceptance", "{}")

    code, _body, err = call(["card", "show", key, "--payload"])
    assert code != 0, f"the payload rendered a wrong-kind {key}: "
    at_payload = _terminal_error(err)
    assert at_payload["code"] == "MALFORMED_COLUMN", at_payload
    assert at_payload["details"] == {"card": key, "column": "acceptance"}, at_payload
    assert "does not hold the shape docs/03 declares for it" in str(at_payload["message"]), (
        f"the list column lost the sentence its own guard writes: {at_payload}"
    )
    assert "parses to" not in str(at_payload["message"]), (
        f"the kind sentence reached a column this table does not declare: {at_payload}"
    )

    code, shown, err = call(["card", "show", key])
    assert code == 0, f"the compact projection refused columns it never reads: {err}"
    assert shown["labels"] == [] and shown["flags"] == {}, shown

    raw = _door_ok(_call(human, "get_card_raw", {"card_key": key}))
    assert raw["acceptance"] == {}, (
        f"the exact view of an undeclared column stopped echoing what it read: {raw}"
    )

    gated = _card(call, "a card whose declared gate the board cannot read", verification=True)
    _to_ready(call, gated)
    _work_closed(call, gated, "llipox", report=True)
    _poison(gated, "verification", "{}")
    code, _body, err = call(
        ["card", "move", gated, "--to", "review_queue", "--actor", "llipox", "--reason", "gate"]
    )
    assert code != 0, "the gate read a wrong-kind declared set as an empty one"
    at_gate = _terminal_error(err)
    assert at_gate["code"] == "MALFORMED_COLUMN", at_gate
    assert at_gate["details"] == {"card": gated, "column": "verification"}, at_gate
    assert "does not hold the shape docs/03 declares for it" in str(at_gate["message"]), at_gate


def test_a_wrong_kind_in_an_attempt_column_is_recorded_open_not_answered(played, call) -> None:
    """A5's open question, pinned as open: no `attempts` column is declared.

    `COLUMN_SHAPES` names `cards` columns, and docs/06 records the wrong-kind
    `verification_results` as a question this build does not answer. So the object stored
    here is echoed by both doors — the terminal's `attempt history` and the door's
    `get_attempts`, compared **to each other** — and the `review_queue` gate moves the card,
    because it iterates what it read and this card declares no command to cover. Changing
    that behavior is a later card's decision, and this is the assertion that says what
    today's is: a guard this card did not write answers nothing here, and the answers that
    already existed did not move.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a closed attempt whose report is an object")
    _to_ready(call, key)
    attempt = _work_closed(call, key, "llipox")
    _store(attempt, _LABELS_OBJECT)

    rows = _attempts_for(call, key)
    assert len(rows) == 1, rows
    assert rows[0]["verification_results"] == {}, (
        f"the terminal stopped echoing a wrong-kind report it refuses nothing over: {rows}"
    )
    entries = _door_ok(_call(human, "get_attempts", {"card_key": key}))["attempts"]
    assert len(entries) == 1, entries
    # The comparison runs over the names both doors print — since KBN-54
    # (2026-12-13) the two doors print one field set, so it is a verbatim one — and
    # what it proves is that the object stored in the column reaches both doors
    # unchanged.
    shared = {name: rows[0][name] for name in rows[0]}
    at_door = {name: dict(entries[0])[name] for name in rows[0]}
    assert at_door == shared, (
        f"the two doors echoed one wrong-kind report differently:\n{at_door}\n{shared}"
    )
    assert dict(entries[0])["verification_results"] == {}, entries

    code, _body, err = call(
        ["card", "move", key, "--to", "review_queue", "--actor", "llipox", "--reason", "gate"]
    )
    assert code == 0, (
        "this card invented a refusal over an attempts column docs/06 leaves open: "
        f"{err or code}"
    )
    assert _stage(call, key) == "review_queue", "the gate moved a card it should not have moved"
