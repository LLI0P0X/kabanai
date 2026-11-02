"""KBN-60: unparseable `attempts.verification_results` refuses, and it names the attempt.

docs/03 types `attempts.verification_results` as JSON text, and KBN-52 settled the
read's copy rule: both history doors run the stored text through
`attempts.service.reported_items` and repair nothing. That presumed the text
**parses**. Two reads called `json.loads` with no guard, so stored text that will not
parse left the process instead of refusing the ask:

* `get_attempts` answered a call with **no body at all** (`structured_content` null,
  `is_error` true), and `attempt history` let the `JSONDecodeError` out of the verb —
  a traceback in a real process, an exception straight out of `main` in a test —
  although `cli.py` catches `Rejected` a few lines away, because nothing had raised it;
* the `review_queue` entry gate raised out of `move_stage` naming nothing: neither
  refused with a code nor allowed, the card left in `in_progress` with nothing on the
  record saying why.

The naming question this card owns is not KBN-50's: `MALFORMED_COLUMN` named a `card`
and a `column`, and this column belongs to an **attempt**. docs/06 decided it before
the code (legitimacy 3, authorized by the board owner when this card was filed): a
column of a card row keeps the pair it has always carried, and a column of an attempt
row adds the **`attempt`** whose text is damaged — a single consult answers
`{card, column, attempt}` and a scan's `malformed` pairs each carry `attempt` beside
the two names they already had. Naming only the card names no row anyone can locate in
a table where one card owns as many attempts as its budget allows; naming only the
attempt carries an id the caller never typed, which the rule this doc holds everywhere
else forbids (`ALREADY_CLAIMED` names a name, a `blocked_by` refusal names blockers by
card key). Both alternatives are recorded and refused there.

What this file pins:

* **C2 — the history is a scan, whole and named** — one damaged attempt refuses the
  **whole** history with the scan's `details` (`malformed` pairs carrying `card`,
  `column` **and** `attempt`, sorted by card key, then column, then attempt id;
  `count` their number). Both doors are compared to **each other**, never to wording
  copied out of the docs, and the REST sibling carries the same refusal as its own
  403. `--limit 1` answers the refusal an uncut read answers, because the guard
  consults every attempt row of the named card before any cut; one refusal names
  **every** damaged row of that card, and a card's scan never names another card's
  attempt;
* **C3 — the gate refuses, and the refused move writes nothing** — the gate answers
  `MALFORMED_COLUMN` with the single-attempt consult's `{card, column, attempt}` and
  **not** its own `ILLEGAL_MOVE`, whose `declared`/`not_ok` pair would be built out of
  the report the board could not read: the parse refusal **outranks** the verdict
  refusal. The card keeps `in_progress`, no `card.moved` row reaches the feed, the
  project gains no card, the lease state is untouched, and the stored report is still
  the damage that was planted — every one of those read back through board verbs
  (`card show`, `events show`, `card list`, `attempt current`, `get_card_raw`) and
  never through sqlite;
* **the radius of each ask** — the history reads every attempt row of the card, so it
  refuses over a damaged **earlier** attempt whose card's latest attempt is clean; the
  gate consults only that latest row, so the same board lets that move land, with its
  `card.moved` row in the feed. That landed move is also the positive control for the
  no-write claim above: the refusal was a refusal, not a stage machine that stopped
  answering;
* **the other direction** — well-formed text answers what it always answered: the gate
  refuses `ILLEGAL_MOVE` naming `details.declared` and `details.not_ok` over a report
  that honestly says a declared command failed, and a clean history answers its rows at
  both doors. A guard that refuses the healthy as well as the damaged fails here;
* **C5 — not built, pinned as not built** — no verb re-types one attempt's stored
  report. `complete_attempt` answers an already-closed attempt idempotently **before**
  it writes anything, so handing the same closed `attempt_id` a well-formed report
  changes nothing: the history still refuses over the same attempt afterwards. Damage
  and repair in this file are stored writes, which is the only way this state exists.

Every plant here is text that does not parse at all: a `verification_results` that
parses cleanly into the wrong JSON kind is KBN-56's question. And no `cards` column is
damaged anywhere in this file — the pinned card-column asks
(`tests/test_scan_column_shape.py`, `tests/test_claim_column_consult.py`,
`tests/test_column_consult_guard.py`, `tests/test_infra_fix_scan_guard.py`) answer
their two-name pairs, and this widening leaves those bodies byte-identical.

Damage is planted the way `tests/test_infra_fix_scan_guard.py` plants it: one named
`sa.text` statement, never composed, keyed by the identity the board speaks — the
attempt id the claim handed back, which a card read still answers because the damage
sits in an attempt row. Both doors run through one board: the CLI caller the `call`
fixture binds, and an MCP door of its own per call. Every test is synchronous: the CLI
verbs run their own event loop, so door calls are wrapped, not awaited.
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: One statement, one column, never a composed one, keyed by the attempt id the claim
#: handed back. The id is available here — unlike the card-keyed statement of
#: `tests/test_infra_fix_scan_guard.py` — because an undecodable **attempt** column
#: leaves every read of the *card* answering, so this file can ask the board for the
#: row it is about to damage, and damage it again afterwards.
_PLANT = sa.text("update attempts set verification_results = :value where id = :attempt")

#: Unparseable text, never a well-formed value of the wrong JSON kind (KBN-56 owns
#: that): a report cut off mid-item is neither an array, an object nor a string.
_BAD_REPORT = '[{"cmd": "uv run pytest -q", "ok"'
_OTHER_BAD = "not json at all"

#: The command the gate's cards declare, and reports about it. One declared command so
#: `declared` and `not_ok` read cleanly in an assertion, and the close is coverage-clean
#: (`complete_attempt` refuses an `outcome=success` report that leaves a declared
#: command unmentioned, docs/06 `INCOMPLETE_VERIFICATION`) — presence asked, verdict not.
_DECLARED = "uv run pytest -q"
_HONEST = [{"cmd": _DECLARED, "ok": True, "output_ref": "pytest: 3 passed"}]
_FAILING = [{"cmd": _DECLARED, "ok": False, "output_ref": "pytest: 2 failed"}]

#: The well-formed text a **stored** repair writes back, through the same statement: a
#: failing verdict, so that a column which parses answers the gate's own `ILLEGAL_MOVE`
#: instead of landing a move. The two refusals then differ by their code and by nothing
#: else about the walk — the damage answer and the verdict answer are one gate's two
#: readings of one column.
_REPAIRED_REPORT = json.dumps(_FAILING)

#: The column this card's damage sits in, named once so a pair under test states the
#: column the board names rather than a string a test invented.
_COLUMN = "verification_results"


async def _wire(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None]:
    """One tool call over the wire, through a door of its own.

    Both halves of the answer come back untouched, because the crash this card fixes
    reaches the client as a call with **no body at all** (`structured_content` null,
    `is_error` true), and a helper that read structured content before the test could
    look would hide the difference between a refusal and a bodyless crash.
    """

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
    content = None if answer.structured_content is None else dict(answer.structured_content)
    return bool(answer.is_error), content


def _ask(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None]:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _call(token: str, tool: str, arguments: dict) -> dict:
    """An ask this door is expected to answer: its body, with a loud fail otherwise."""

    is_error, content = _ask(token, tool, arguments)
    assert content is not None, f"the door answered `{tool}` with no body at all: {is_error}"
    assert "error" not in content, f"the door refused an ask it should answer: {content}"
    return content


def _door_error(token: str, tool: str, arguments: dict) -> dict:
    """The `error` body a door call answered.

    Parsing is the assertion: on `main` the same ask ends as a bodyless call, because a
    `JSONDecodeError` out of the history read reaches the SDK as `is_error` with nothing
    structured, so this fails over the missing body instead of comparing nothing.
    """

    is_error, content = _ask(token, tool, arguments)
    assert content is not None, (
        f"the door answered `{tool}` with no refusal body at all: is_error={is_error}"
    )
    assert "error" in content, f"the door answered success where a refusal was due: {content}"
    return dict(content["error"])


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over an unparseable column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _refusal_shape(body: dict) -> dict:
    """A refusal body carries the transport's names and no rows of its own."""

    assert set(body) <= {"code", "message", "legal", "details"}, (
        f"a refusal body answered other keys: {body}"
    )
    assert "attempts" not in body, f"a refused history answered rows beside its refusal: {body}"
    return body


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str) -> str:
    """A card in `kaban` declaring one verification command, as `card add` takes it."""

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            title,
            "--verification",
            f"{_DECLARED}|the card's own check",
        ]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _close(token: str, attempt: str, items: list) -> None:
    """Close an attempt at the **door**, reporting `items` as its own honest run."""

    closed = _call(
        token,
        "complete_attempt",
        {"attempt_id": attempt, "outcome": "success", "verification_results": items},
    )
    assert closed.get("status") == "completed", f"the door refused an honest report: {closed}"


def _worked(token: str, call, title: str, *, items: list = _HONEST) -> tuple[str, str]:
    """One card claimed and closed at the door: its key and the attempt id it produced.

    The report is stored by a real close, so the damage this file plants later sits on
    a column the write path wrote, not on a column no verb would ever accept.
    """

    key = _card(call, title)
    _to_ready(call, key)
    answer = _call(token, "claim_task", {"card_key": key})
    assert answer.get("stage") == "in_progress", f"the card could not be claimed: {answer}"
    attempt = str(answer["attempt"])
    _close(token, attempt, items)
    return key, attempt


def _second_attempt(token: str, call, key: str, *, items: list = _HONEST) -> str:
    """One more attempt on a card sitting in `in_progress`, by the same actor.

    The board's own road, no stored trick: `in_progress -> ready` is a legal move and
    belongs to whoever produced the last attempt, then the claim takes a fresh lease.
    That is the state an agent that failed and retried is really in, which is why
    "which attempt does each ask read" is a question about two live rows on one card.
    """

    moved = _call(token, "move_stage", {"card_key": key, "to": "ready", "reason": "a retry"})
    assert str(moved.get("stage")) == "ready", f"the card did not come back to ready: {moved}"
    answer = _call(token, "claim_task", {"card_key": key})
    assert answer.get("stage") == "in_progress", f"the second claim failed: {answer}"
    attempt = str(answer["attempt"])
    assert attempt, "the second claim answered no attempt id"
    _close(token, attempt, items)
    return attempt


def _store(attempt: str, text: str) -> None:
    """One stored write into one attempt's `verification_results`, past every verb.

    Past every verb **on purpose**, and that is the not-built half of this card stated
    as a fact rather than a comment: no verb of this build re-types one attempt's
    stored report. `complete_attempt` writes this column at the close and writes no
    closed row, and no other write of it exists, so a damaged stored report has no
    repair route at either door and the board's answer to it is the refusal. Damage and
    repair are both stored writes here because that is the only way this state exists
    at all — which is how the earlier build left six real rows (docs/06 `get_attempts`,
    KBN-52). Keyed by the attempt id the claim handed out: the identity the board speaks
    and the one the refusal names back.
    """

    async def run() -> None:
        async with transaction() as conn:
            await conn.execute(_PLANT, {"value": text, "attempt": attempt})

    asyncio.run(run())


def _history(call, key: str, *argv: str) -> list:
    """`attempt history`, answered: its rows, with a loud fail over a refusal."""

    code, body, err = call(["attempt", "history", "--card", key, *argv])
    assert code == 0, f"the terminal refused a history it should answer: {err}"
    assert isinstance(body, list), f"`attempt history` printed {body!r}, not a row array"
    return list(body)


def _door_history(token: str, key: str, **extra: int) -> list:
    """`get_attempts`, answered: its entries, with a loud fail over a refusal."""

    rows = _call(token, "get_attempts", {"card_key": key, **extra})["attempts"]
    return [dict(row) for row in rows]


def _door_row(token: str, key: str) -> dict:
    """The single entry this board's history answers for one card, at the MCP door."""

    entries = _door_history(token, key)
    assert len(entries) == 1, entries
    return entries[0]


def _stage(call, key: str) -> str:
    """The stage of a card, read off the compact `card show` projection."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the compact projection refused a card it can read: {err}"
    return str(body["stage"])


def _feed(call, key: str | None = None) -> list:
    """This project's feed — or one card's slice of it — through the board's own read.

    Never an empty comparison: the walks here publish card and attempt rows first, so
    a feed that went unrecorded trips this helper rather than hiding a write.
    """

    argv = ["events", "show", "--card", key] if key else ["events", "show", "--project", "kaban"]
    code, rows, err = call(argv)
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the walk published no feed rows to compare"
    return list(rows)


def _listing(call) -> list[str]:
    """Every key this project's unfiltered listing answers, **sorted**.

    The compact row parses no attempt column (docs/06 `list_cards`, KBN-50), so this
    read still answers over a project whose attempts hold undecodable reports — which is
    what makes it a read that can ask "did the refused move write a card?" while the
    history cannot answer anything at all.
    """

    code, rows, err = call(["card", "list", "--project", "kaban", "--limit", "50"])
    assert code == 0, f"the unfiltered listing refused over a column it never reads: {err}"
    assert isinstance(rows, list), f"`card list` printed {rows!r}, not a row array"
    return sorted(str(row["key"]) for row in rows)


def _lease(call, actor: str) -> object:
    """The actor's live lease, or `{"lease": None}` (`attempt current`)."""

    code, body, err = call(["attempt", "current", "--project", "kaban", "--actor", actor])
    assert code == 0, f"the board refused its own lease read: {err}"
    return body


def _raw(token: str, key: str) -> dict:
    """The exact card view (`get_card_raw`), which answers precisely because the damage
    sits in an attempt row and no card column was touched.
    """

    return _call(token, "get_card_raw", {"card_key": key})


def _rest(token: str, key: str) -> tuple[int, dict]:
    """`GET /cards/{key}/attempts`: its status and body, through a server of its own.

    `served()` in `tests/test_rest_transport.py` is the model: docs/09 builds one MCP
    door per server instance and its session manager `run()` is one-shot, so each ask
    takes a fresh pair instead of the module instance `kabanai.main` carries for uvicorn.
    """

    application, _door = create_app()
    with TestClient(application) as client:
        found = client.get(
            f"/cards/{key}/attempts", headers={"Authorization": f"Bearer {token}"}
        )
    return found.status_code, dict(found.json())


def test_one_damaged_attempt_refuses_the_whole_history_at_both_doors(played, call) -> None:
    """Acceptance `C2`, single row: the history refuses by name instead of crashing.

    One card, one closed attempt, and that attempt's stored report cut off mid-item.
    Both doors answer `MALFORMED_COLUMN`, and the two bodies are compared to **each
    other** — one service read behind both, so one damaged row cannot mean two things
    depending on which door asked. On `main` neither comparison is reachable: the door
    call comes back with no body at all, and the terminal's verb dies with the
    `JSONDecodeError` itself instead of answering.

    `details` carry the scan's shape with the third name this card added: `malformed`
    pairs of `card`, `column` **and** `attempt`, `count` their number. The `card` is the
    one the caller typed and the `attempt` is the row the damage sits in — names a
    caller can act on, since no verb of this build re-types a stored report and whoever
    fixes it has to know which attempt to look at. No entry arrives beside the refusal,
    and the refusal says nothing about a verdict: a board that cannot read the report
    has no verdict to report.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "historybot", 2)
    key, attempt = _worked(worker, call, "a card whose stored report will not parse")
    _store(attempt, _BAD_REPORT)
    feed = _feed(call, key)

    code, body, err = call(["attempt", "history", "--card", key])
    assert code != 0, f"the history answered damaged text as a result: {body}"
    assert body == {}, f"a refused history printed a payload anyway: {body}"
    at_terminal = _refusal_shape(_terminal_error(err))
    at_door = _refusal_shape(_door_error(worker, "get_attempts", {"card_key": key}))
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the history answered damaged text without a name: {at_terminal}"
    )
    assert at_door == at_terminal, (
        f"the two doors answered one damaged history differently:\n{at_door}\n{at_terminal}"
    )
    assert at_terminal["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": attempt}],
        "count": 1,
    }, f"the refusal did not name the attempt whose text is damaged: {at_terminal}"
    # The scan names a damaged column, not a stage: no `legal` set, no verdict names.
    assert "legal" not in at_terminal, f"a damage refusal named legal moves: {at_terminal}"
    assert "declared" not in at_terminal["details"], (
        f"an unreadable report invented a declared set: {at_terminal}"
    )

    # The card itself still answers every read: the damage is an attempt row, and no
    # card column was touched. This is also the read-back showing the planted text was
    # left standing — the exact view still reports the card's own declared gate.
    raw = _raw(human, key)
    assert str(raw["stage"]) == "in_progress", f"a refused read moved the card: {raw}"
    assert [str(item["cmd"]) for item in raw["verification"]] == [_DECLARED], raw
    assert _stage(call, key) == "in_progress"
    assert _feed(call, key) == feed, "a refused read wrote feed rows"


def test_a_limit_cut_hides_no_damaged_attempt_of_the_history(played, call) -> None:
    """Acceptance `C2`, order: damage outranks the cut (KBN-50's rule, now for attempts).

    Two attempts of one card, the **older** one holding undecodable text and the newest
    one reporting honestly — so a cut that kept only the newest row would answer a
    clean-looking history and hide the damage. The guard consults every attempt row of
    the named card **before** any cut, so `--limit 1` at the terminal and `limit 1` at
    the door answer the same refusal an uncut read answers. The three bodies are
    compared to each other.

    And the refusal names the damaged attempt, not the honest newest one the cut would
    have kept: the scan names every damaged row it read, never every row it read.
    """

    worker = _agent(call, "cutter", 2)
    key, first = _worked(worker, call, "the card whose first attempt went unreadable")
    second = _second_attempt(worker, call, key)
    assert second != first, "the retry did not produce a second attempt row"
    _store(first, _BAD_REPORT)

    uncut = _terminal_error(call(["attempt", "history", "--card", key])[2])
    cut = _terminal_error(call(["attempt", "history", "--card", key, "--limit", "1"])[2])
    at_door = _door_error(worker, "get_attempts", {"card_key": key, "limit": 1})
    assert uncut["code"] == "MALFORMED_COLUMN", uncut
    assert cut == uncut, f"a `limit` cut hid the damage:\n{cut}\n{uncut}"
    assert at_door == uncut, (
        f"the door and the terminal cut the damage differently:\n{at_door}\n{uncut}"
    )
    assert uncut["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": first}],
        "count": 1,
    }, f"the refusal named the wrong attempt of the card: {uncut}"


def test_one_refusal_names_every_damaged_attempt_in_the_order_docs06_states(
    played, call
) -> None:
    """The scan's completeness, and the order the widened doc states for the new name.

    One card, both attempts damaged: **one** refusal names **both**, because a scan that
    named only the row it reached first would send a caller into a retry loop that
    uncovers one damaged row per ask (docs/06 06-conventions, KBN-50's reason for the
    scan shape in the first place). The pairs come sorted by card key, then column, then
    **attempt** id — expected here by sorting the two ids the board handed out, not by
    assuming which one a clock wrote first.

    Both doors again, and a `limit 1` cut answers the same two-pair refusal: the cut is
    not what decides the radius. Then the other half of the radius sentence: a history
    scan reads the named card's rows and no others, so a second damaged card of the same
    project answers its own single-pair refusal.
    """

    worker = _agent(call, "counter", 2)
    key, first = _worked(worker, call, "a card whose every attempt went unreadable")
    second = _second_attempt(worker, call, key)
    _store(first, _BAD_REPORT)
    _store(second, _OTHER_BAD)
    expected = [
        {"card": key, "column": _COLUMN, "attempt": attempt} for attempt in sorted((first, second))
    ]

    at_terminal = _terminal_error(call(["attempt", "history", "--card", key])[2])
    at_door = _door_error(worker, "get_attempts", {"card_key": key})
    cut = _terminal_error(call(["attempt", "history", "--card", key, "--limit", "1"])[2])
    assert cut == at_terminal == at_door, (
        f"the radius of the refusal changed with the cut or the door:\n{cut}\n{at_door}"
    )
    assert at_terminal["code"] == "MALFORMED_COLUMN", at_terminal
    assert at_terminal["details"] == {"malformed": expected, "count": 2}, (
        f"one refusal did not name both damaged attempts in the order docs/06 states: "
        f"{at_terminal}"
    )

    other_key, other = _worked(worker, call, "another card whose report will not parse")
    _store(other, _BAD_REPORT)
    elsewhere = _door_error(worker, "get_attempts", {"card_key": other_key})
    assert elsewhere["details"] == {
        "malformed": [{"card": other_key, "column": _COLUMN, "attempt": other}],
        "count": 1,
    }, f"a card's history named another card's attempt: {elsewhere}"


def test_the_review_gate_refuses_over_an_unreadable_report_and_writes_nothing(
    played, call
) -> None:
    """Acceptance `C3`: the gate refuses by name, and the refused move lands nothing.

    A card claimed and closed `success` at the door, its honest report then damaged at
    the column, and the `review_queue` move asked at both doors. On `main` the move
    raised out of `move_stage`: the terminal's verb died with the `JSONDecodeError`, the
    door carried no structured refusal, and no code was named. Now both doors answer
    `MALFORMED_COLUMN`
    with the **single-attempt consult's** `{card, column, attempt}` — one set of names,
    not a list, because the gate reads exactly one attempt row: its card's latest.

    The parse refusal **outranks** the gate's own `ILLEGAL_MOVE`, exactly as damaged
    `labels` outrank `UNKNOWN_LABEL` in the KBN-50 order: `declared`/`not_ok` are built
    out of the very report the board could not read, so an answer carrying them would be
    a verdict list the board made up.

    Then the half that made this worth filing: the refused move wrote **nothing of its
    own**. The card keeps `in_progress`, no `card.moved` row reaches the feed, the
    project gains no card, the lease state is untouched, the exact view carries no links,
    and the stored report is still the damage that was planted — asking the history again
    answers the same attempt pair, so a read that could not read rewrote nothing. Every
    read-back is a board verb, never the database.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "gatebot", 2)
    key, attempt = _worked(worker, call, "a closed card whose report the gate cannot read")
    _store(attempt, _BAD_REPORT)
    feed = _feed(call)
    keys = _listing(call)
    lease = _lease(call, "gatebot")
    assert _stage(call, key) == "in_progress", "the walk did not leave the card in progress"

    code, body, err = call(
        ["card", "move", key, "--to", "review_queue", "--actor", "gatebot", "--reason", "gate"]
    )
    assert code != 0, f"the gate let a card through on a report it could not read: {body}"
    assert body == {}, f"a refused gate move printed a payload: {body}"
    at_terminal = _refusal_shape(_terminal_error(err))
    at_door = _refusal_shape(
        _door_error(worker, "move_stage", {"card_key": key, "to": "review_queue", "reason": "gate"})
    )
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the gate answered damaged text without a name: {at_terminal}"
    )
    assert at_door == at_terminal, (
        f"the two doors answered one gate refusal differently:\n{at_door}\n{at_terminal}"
    )
    assert at_terminal["details"] == {
        "card": key,
        "column": _COLUMN,
        "attempt": attempt,
    }, f"the gate refusal did not carry the single-attempt consult's three names: {at_terminal}"
    assert "malformed" not in at_terminal["details"], (
        f"the gate answered a scan shape for a consult of one row: {at_terminal}"
    )
    assert "declared" not in at_terminal["details"] and "not_ok" not in at_terminal["details"], (
        f"the gate built a verdict list out of the report it could not read: {at_terminal}"
    )
    assert "legal" not in at_terminal, f"a damage refusal named legal moves: {at_terminal}"

    # None of the refused move's own effects landed.
    assert _stage(call, key) == "in_progress", "a refused gate move changed the card's stage"
    assert _feed(call) == feed, (
        f"a refused gate move touched the feed: {_feed(call)[len(feed) :]}"
    )
    assert _listing(call) == keys, "a refused gate move wrote a card"
    assert _lease(call, "gatebot") == lease, "a refused gate move touched the lease state"
    raw = _raw(human, key)
    assert str(raw["stage"]) == "in_progress", f"the exact view disagrees about the stage: {raw}"
    assert raw["links"] == [], f"a refused gate move linked the card: {raw['links']}"
    # The damage is still the damage that was planted: the history answers the same
    # attempt pair it answered before the move was asked.
    history = _door_error(worker, "get_attempts", {"card_key": key})
    assert history["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": attempt}],
        "count": 1,
    }, f"a read that could not read rewrote the stored report: {history}"


def test_the_history_refuses_where_the_gate_consults_and_vice_versa(played, call) -> None:
    """The radius of each ask, pinned rather than assumed, on one card and two attempts.

    The history scan reads **every** attempt row of the card; the gate consults exactly
    the one row it reads, its card's **latest** attempt. This board separates the two:
    an older attempt damaged, the latest one honest.

    * the history refuses, naming the older attempt — so the widened set reaches a row
      no door would hand over under a `limit 1` cut;
    * the `review_queue` move **lands**, because the gate never consulted that row: an
      earlier damaged attempt does not refuse a move whose report reads cleanly.

    The landed move is also the positive control for the no-write claim in the test
    above: the same card, the same gate, one `card.moved` row in the feed, so that
    refusal was a refusal and not a stage machine that had stopped answering.
    """

    worker = _agent(call, "radius", 2)
    key, first = _worked(worker, call, "a card whose earlier attempt went unreadable")
    second = _second_attempt(worker, call, key)
    _store(first, _BAD_REPORT)

    assert second != first, "the retry produced no second attempt row: two rows are the question"
    refused = _door_error(worker, "get_attempts", {"card_key": key})
    assert refused["code"] == "MALFORMED_COLUMN", refused
    assert refused["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": first}],
        "count": 1,
    }, f"the history named the wrong row of the card: {refused}"

    feed = _feed(call, key)
    landed = _call(worker, "move_stage", {"card_key": key, "to": "review_queue", "reason": "gate"})
    assert str(landed.get("stage")) == "review_queue", (
        f"the gate refused a move over a latest attempt it can read: {landed}"
    )
    assert _stage(call, key) == "review_queue"
    rows = _feed(call, key)
    assert len(rows) == len(feed) + 1, f"the landed move published {len(rows) - len(feed)} rows"
    # The one new row is the `card.moved` docs/04 says a stage move owes, and its
    # payload carries the move by name: from, to, and the reason the caller stated.
    moved = [row for row in rows if row["type"] == "card.moved"]
    assert moved[-1]["payload"] == {
        "from_stage": "in_progress",
        "to_stage": "review_queue",
        "reason": "gate",
    }, f"the landed move recorded {moved[-1]['payload']!r} instead of the move it made"

    # The landed move changed the stage, not the store: the history of this card still
    # refuses over the older attempt, which is the scan and the consult answering the same
    # two rows differently on one board rather than one of them being stuck.
    still = _door_error(worker, "get_attempts", {"card_key": key})
    assert still["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": first}],
        "count": 1,
    }, f"a stage move rewrote an attempt row it never wrote: {still}"


def test_the_gate_answers_its_own_verdict_refusal_when_the_report_parses(
    played, call
) -> None:
    """The other direction, first half: readable text still gets a verdict refusal.

    Well-formed text that says a declared command **failed** is outside this set: the
    gate reads the report and answers its own `ILLEGAL_MOVE` with `details.declared`
    and `details.not_ok` naming the gap. That is what makes the parse refusal an
    **ordering** rather than a replacement — the verdict refusal is still there, intact,
    for a report the board can read. The pinned shape of those `details` lives in
    `tests/test_report_coverage.py` and `tests/test_report_item_shape.py`; this asks the
    same gate for a card whose column this file's walk wrote, and the pair answers the
    same names.

    The refused move still writes nothing, and the clean report still reads back at the
    history — the guard refuses damage, so a clean column is not a refusal.
    """

    worker = _agent(call, "verdictbot", 2)
    key, attempt = _worked(
        worker, call, "a card that honestly reported a failing gate", items=_FAILING
    )
    assert _stage(call, key) == "in_progress"
    feed = _feed(call, key)

    code, body, err = call(
        ["card", "move", key, "--to", "review_queue", "--actor", "verdictbot", "--reason", "gate"]
    )
    assert code != 0, f"the gate accepted a failing report: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        worker, "move_stage", {"card_key": key, "to": "review_queue", "reason": "gate"}
    )
    assert at_terminal["code"] == "ILLEGAL_MOVE", (
        f"a readable report got a damage answer instead of a verdict: {at_terminal}"
    )
    assert at_door == at_terminal, (
        f"the two doors answered the gate differently:\n{at_door}\n{at_terminal}"
    )
    assert at_door["details"] == {"declared": [_DECLARED], "not_ok": [_DECLARED]}, (
        f"the verdict refusal lost its own names: {at_door}"
    )
    assert _stage(call, key) == "in_progress", "the verdict refusal moved the card it refused"
    assert _feed(call, key) == feed, "the verdict refusal wrote feed rows"

    rows = _history(call, key)
    assert [row["attempt"] for row in rows] == [attempt], rows
    assert rows[0]["verification_results"] == _FAILING, rows


def test_a_clean_history_answers_its_rows_at_both_doors(played, call) -> None:
    """The other direction, second half: a guard refuses damage and nothing else.

    No damaged row anywhere on this board, and both doors answer their rows: the
    history of one closed attempt, the door's entry and the terminal's row agreeing on
    every key the terminal answers, and the report itself back as the close stored it.
    `ScanColumns.refuse` on a clean scan is a no-op, never a success claim of its own,
    and this is the test that catches a guard wired to refuse the healthy as well as the
    damaged. The reviewer and the producer read one history, which is what the trust
    mechanism of docs/04 needs.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "cleanbot", 2)
    key, attempt = _worked(worker, call, "a card whose report parses fine")

    rows = _history(call, key)
    assert [row["attempt"] for row in rows] == [attempt], rows
    assert rows[0]["verification_results"] == _HONEST, rows

    entries = _door_history(worker, key)
    assert len(entries) == 1, entries
    shared = {name: value for name, value in entries[0].items() if name in rows[0]}
    assert shared == rows[0], (
        "the two doors answer one clean attempt differently, so they are not one read "
        f"path: mcp={entries[0]} cli={rows[0]}"
    )
    assert entries[0]["verification_results"] == _HONEST, entries
    assert [_door_row(human, key)] == entries, "the reviewer and the producer read differently"


def test_the_rest_sibling_propagates_the_same_refusal_as_its_own_403(played, call) -> None:
    """docs/06's reach sentence, third door: REST carries the code and the names.

    `GET /cards/{key}/attempts` sits over the same service read, so the widening reaches
    it too and it propagates the history's refusal as its own 403 with the same
    `details`, in the body shape `tests/test_rest_transport.py` holds for every route.
    A GET writes nothing on any build, so the load-bearing no-write claim belongs to the
    gate test; what this pins is that the fix is not a two-door fix with a third door
    still raising, where a traceback would reach a later milestone's web UI as a 500.

    The compact projections keep answering the same card: the widening reaches the
    history and the gate, not the reads that never consult the column.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "restbot", 2)
    key, attempt = _worked(worker, call, "a card whose history the REST door cannot read")
    _store(attempt, _BAD_REPORT)

    status, body = _rest(human, key)
    assert status == REFUSAL_STATUS, f"the REST sibling answered damaged text as {status}: {body}"
    assert set(body) == {"error"}, body
    refusal = _refusal_shape(dict(body["error"]))
    assert refusal["code"] == "MALFORMED_COLUMN", refusal
    assert refusal["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": attempt}],
        "count": 1,
    }, refusal
    at_door = _door_error(worker, "get_attempts", {"card_key": key})
    assert at_door == refusal, (
        f"the REST sibling and the MCP door answered one damaged history differently:\n"
        f"{refusal}\n{at_door}"
    )
    assert _stage(call, key) == "in_progress"
    assert key in _listing(call), "the compact listing stopped answering a damaged-attempt card"


def test_no_verb_repairs_one_attempt_s_stored_report(played, call) -> None:
    """Acceptance `C5`, the not-built half, pinned as a refusal rather than a comment.

    The docs' answer to a damaged stored report is the refusal, not a repair: no verb of
    this build re-types one attempt's `verification_results`. The walk states the claim
    against the one verb a caller might try — `complete_attempt`, which writes this
    column at the close — and the service answers an already-closed attempt
    **idempotently**, before it writes anything. So handing the same closed `attempt_id`
    a well-formed report is accepted and changes nothing: the history still refuses over
    that same attempt afterwards, and the card still cannot pass the gate.

    The repair that does exist is a **stored** write, which is how the damaged state got
    here in the first place: whoever holds the file fixes it by hand, and the board says
    so by name instead of inventing the report for them. Once the column parses, the
    identical gate move answers its own verdict refusal rather than a damage one, which
    is what shows the two refusals are one code with two radii and not a stuck card.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "repairbot", 2)
    key, attempt = _worked(worker, call, "a card whose damaged report has no repair verb")
    _store(attempt, _BAD_REPORT)

    # The close on a closed attempt answers idempotently, and stores nothing.
    again = _call(
        worker,
        "complete_attempt",
        {"attempt_id": attempt, "outcome": "success", "verification_results": _HONEST},
    )
    assert str(again.get("attempt")) == attempt, again
    assert str(again.get("status")) == "completed", again
    still = _door_error(worker, "get_attempts", {"card_key": key})
    assert still["code"] == "MALFORMED_COLUMN", (
        f"a re-close overwrote the damaged report it was told to leave alone: {still}"
    )
    assert still["details"] == {
        "malformed": [{"card": key, "column": _COLUMN, "attempt": attempt}],
        "count": 1,
    }, still
    gate = _door_error(worker, "move_stage", {"card_key": key, "to": "review_queue", "reason": "g"})
    assert gate["code"] == "MALFORMED_COLUMN", (
        f"the gate read a report no verb repaired: {gate}"
    )
    assert _stage(call, key) == "in_progress"

    # The only repair is at the store: same statement, well-formed text — here the
    # failing verdict the producer should have stored at the close. Afterwards the gate
    # answers its own refusal for the first time on this card, naming the declared set it
    # can now read, and the history answers the row instead of refusing over it.
    _store(attempt, _REPAIRED_REPORT)
    rows = _history(call, key)
    assert [row["attempt"] for row in rows] == [attempt], rows
    assert rows[0]["verification_results"] == _FAILING, rows
    asked = call(
        ["card", "move", key, "--to", "review_queue", "--actor", "repairbot", "--reason", "g"]
    )
    assert asked[0] != 0, f"the gate accepted a repaired but failing report: {asked[1]}"
    verdict = _terminal_error(asked[2])
    assert verdict["code"] == "ILLEGAL_MOVE", (
        f"a repaired column changed the gate's answer away from its own verdict: {verdict}"
    )
    assert verdict["details"] == {"declared": [_DECLARED], "not_ok": [_DECLARED]}, verdict
    assert _raw(human, key)["stage"] == "in_progress", "the repaired card moved without being asked"
