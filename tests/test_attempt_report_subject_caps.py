"""KBN-63: the blobs an attempt reports are capped, kind-guarded, and readable back.

docs/03 types `attempts.pointers` and `attempts.usage` as JSON objects with a `{}`
default, and the close was the only place either was written. Both went in **uncapped and
unshaped**: the sibling column `verification_results` had been measured against
`limits.card_payload_tokens` since KBN-38 as the subject `attempt.verification_results`,
while these two took a value of any size, and nothing asked whether what arrived was the
object the column is declared to hold. So a run could file a 200 KB transcript and close,
and the row could then hold text in a shape no read was able to copy.

And no verb read them back. `get_attempts` and `attempt history` answered
`verification_results` through KBN-52's shared parse and nothing else, so the pointers a
producer filed — branch, commits, transcript — were write-only, while
`cards.service._debrief_line` parsed that same column at *render* time to build a card
payload's `Previous attempts` line.

The rules the board owner ruled for this card, and which docs/06, docs/06-conventions and
docs/09 now state (see the two doc commits), are what this file pins:

* **validated data, outer kind only** — an argument that is not an object is
  `MALFORMED_ARGUMENT`, the code `complete_attempt` already used for a bad report item,
  `details` naming the `column` and the `found` kind, refused **before the attempt row
  closes and before any part of the report is stored**. The *inner* keys are not a grammar
  this build enforces (KBN-64 asks that question), so `{}` and `{"branch": "b"}` are both
  stored exactly as sent and a `commits` holding a number is nobody's refusal here.
* **one cap, five subjects** — both values are measured under the **existing** setting
  `limits.card_payload_tokens`, as `attempt.pointers` and `attempt.usage`, on the JSON
  text the column would hold: the same form and the same measure as the report measured
  three lines above them in the same service call. No new setting key joined, and
  `BUDGET` carries `subject`/`unit`/`cap`/`measured` at both doors, with nothing
  truncated, the attempt still leased, and the same `attempt_id` closing afterwards on a
  report that fits.
* **the read is KBN-52's rule again** — the parse is shared
  (`attempts.service.reported_object`, beside `reported_items`), and since KBN-54
  (2026-12-13) so is the projection: one caller-facing item, one field set, built in
  `attempts.service.history_items` and answered the same at every door. Both doors
  answer `pointers` and `usage` keyed exactly as docs/03 keys those columns; an
  attempt that reported neither answers the `{}` the column declares, never `""` and never
  `null`; an object answers the keys it was stored with, **in stored order**, and nothing
  is added to it. KBN-63 recorded the asymmetry as it then was — the door kept its
  `summary`, the terminal kept not — and KBN-54 settled it: both doors answer one field
  set, `summary` among them.
* **the scan's radius moved by column, not by ask** — the history is a scan (KBN-60) and
  now reads three attempt columns per row, so text that will not parse in **any** of them
  refuses the **whole** history at both doors with `MALFORMED_COLUMN`, and one attempt row
  can appear in one `malformed` list once **per unreadable column** of it while `count`
  counts entries, not rows. The `review_queue` gate's consult did not grow: it reads one
  column, and a file that only ever refused would not show that — so one test here pins
  the move still landing over a damaged `pointers`.
* **one report, both doors** — the MCP door gained a `usage` argument. Before this card
  docs/06's `complete_attempt` row named no `usage`, the CLI had `--usage-json`, and the
  tool **silently dropped** the argument it was not declared with: the same report meant
  two things depending on which door filed it. The same `usage` now stores the same bytes
  and refuses alike at either end of the wire.

Where each door answers is **not** the same answer, and this build cannot make it one, so
this file records what each one really says rather than inventing a service refusal no
door can produce:

  * the terminal types both arguments in argparse (`_json_object`), so a non-object never
    reaches the service — the answer is usage text on stderr and exit code 2, **not** a
    docs/06 code and **not** a refusal body;
  * the door's arguments are typed by the MCP SDK's own tool-argument model, so a
    non-object is answered by the SDK's validation prose with `is_error` and **no
    structured body** at all — again no code, and no code can be, because the service
    never saw the ask.
  * The service-level guard is therefore unreachable through either door for a
    wrong-kinded argument today (docs/06's typed-entry transport case), and it is not
    decorative for that reason: `complete` is the one write path to these two columns that
    both doors and everything below them share, so the guard is what keeps a list or a
    word out of a column the read is typed to copy. One test below asks that service call
    **directly, under both doors**, and pins its body, instead of pretending a door said
    it.

What this file deliberately does **not** pin: a stored value that parses cleanly into the
wrong JSON kind — an array in `pointers` — is still copied back as the value it is and
refused by nothing. `cards.columns.COLUMN_SHAPES` is still a `cards` table, so that
question, open for `verification_results` before this card, is now open for all three
attempt columns; docs/06-conventions records it, and records beside it that
`cards.service._debrief_line` parses `pointers` bare for a payload line and runs through
neither guard. Pinning either answer here would freeze a question nobody has settled. The
KBN-56 card-column shape pins and KBN-60's attempt-report pins are unchanged by these
commits, and no `cards` column is damaged anywhere in this file.

The cap is read from settings (`projects.service.resolve`), never typed here: every number
these assertions compare against is the number that board enforces, and one test moves the
project's own override to show the refusal follows it rather than a constant. Damage is
planted the way `tests/test_attempt_column_refusal.py` plants it — one named `sa.text`
statement per column, never a composed one, keyed by the attempt id the claim handed out.
Both doors run against one board per test: the CLI caller the `call` fixture binds, and an
MCP door of its own per ask. Refusal bodies are compared to **each other**, never to
wording copied out of the docs. Every test is synchronous: the CLI verbs run their own
event loop, so door calls are wrapped, not awaited.
"""

import asyncio
import io
import json
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from kabanai.cli import main
from kabanai.core.config import Limits, resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.core.errors import MALFORMED_ARGUMENT, Rejected
from kabanai.core.errors import refusal as render_refusal
from kabanai.core.limits import count_tokens
from kabanai.mcp import Door
from kabanai.modules.attempts.service import complete
from kabanai.modules.projects.service import find_project, resolve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import ValidationError

#: The project these tests build on: the one the `played` fixture owns.
_PROJECT = "kaban"

#: The command the card declares, and the report an honest close files for it. Every
#: close here names it, because `INCOMPLETE_VERIFICATION` asks a `success` report about
#: presence — and a test about a cap or a kind guard has to leave the verdict guard out of
#: the way rather than trip it by accident.
_DECLARED = "uv run pytest -q"
_HONEST = [{"cmd": _DECLARED, "ok": True, "output_ref": "pytest: 3 passed"}]

#: Both reported objects, spelled in a deliberately **unsorted** key order: the read is a
#: copy, so an object that came back alphabetised was re-shaped by something that read it.
#: `pointers` carries docs/03's column vocabulary; `usage` carries no docs' vocabulary at
#: all, which is exactly why KBN-64's inner-key question is still open and why the values
#: of these keys are nobody's refusal in this build.
_POINTERS = {
    "transcript": "runs/KBN-63/transcript.jsonl",
    "branch": "kaban/KBN-63-attempt-report-caps",
    "commits": ["fe7e2ff"],
}
_USAGE = {"tool_calls": 41, "wall_s": 96, "tokens_out": 3120}

#: Stored text that will not parse, planted past every verb. Neither is a well-formed
#: value of the wrong kind — what parses into a list stays the open question docs/06
#: records, and this file refuses to pin it in either direction.
_BAD_POINTERS = '{"branch": "kaban/KBN-63-report'
_OTHER_BAD = "not json at all"

#: One statement, one column, never a composed one, keyed by the attempt id the claim
#: handed back. Two statements rather than one with a column name in it because a test
#: that built its SQL by joining words could plant into a column this file never named.
_PLANT_POINTERS = sa.text("update attempts set pointers = :value where id = :attempt")
_PLANT_USAGE = sa.text("update attempts set usage = :value where id = :attempt")

#: The bytes the write path actually left in the row, read back raw. This is the only
#: place a test may look at storage directly, and only for the claim no verb can carry:
#: that a refused report stored **nothing**, byte for byte. Everything else these tests
#: assert is a board verb's answer.
_READ_ROW = sa.text(
    "select status, verification_results, pointers, usage from attempts where id = :attempt"
)

#: The three columns this card's rules cover, named as docs/03 names them so a pair under
#: test states a column the board names rather than a string a test invented.
_POINTERS_COLUMN = "pointers"
_USAGE_COLUMN = "usage"


async def _wire(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None, str]:
    """One tool call over the wire, with all three halves of the answer kept.

    `is_error` and `structured_content` alone cannot tell a board refusal from the SDK's
    own tool-argument answer: both come back as a failed call, and only the **text** says
    which of the two spoke. A refusal carries a structured `{"error": …}` body; the SDK's
    validation answer carries prose and no body at all — which is the fact this file has
    to be able to distinguish, because it is the difference between a named code and a
    transport that never reached the code.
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
    text = "".join(block.text for block in answer.content if isinstance(block, TextContent))
    return bool(answer.is_error), content, text


def _ask(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None, str]:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _call(token: str, tool: str, arguments: dict) -> dict:
    """An ask this door is expected to answer: its body, with a loud fail otherwise."""

    _is_error, content, text = _ask(token, tool, arguments)
    assert content is not None, f"the door answered `{tool}` with no body at all: {text}"
    assert "error" not in content, f"the door refused an ask it should answer: {content}"
    return content


def _door_error(token: str, tool: str, arguments: dict) -> dict:
    """The `error` body a door call answered.

    A missing body is a failure, not a pass: the SDK's own argument answer arrives with no
    structured content, so a test that wanted a board code would otherwise read the
    absence of a body as agreement.
    """

    is_error, content, text = _ask(token, tool, arguments)
    assert content is not None, (
        f"the door answered `{tool}` with no refusal body at all: is_error={is_error} {text}"
    )
    assert "error" in content, f"the door answered success where a refusal was due: {content}"
    return dict(content["error"])


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err, f"the terminal leaked a traceback:\n{err}"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _refusal_shape(body: dict) -> dict:
    """A refusal body carries the transport's names and no rows of its own."""

    assert set(body) <= {"code", "message", "legal", "details"}, (
        f"a refusal body answered other keys: {body}"
    )
    return body


def _agent(call: Callable, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", _PROJECT, "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", _PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _human_token(call: Callable, name: str) -> str:
    """A token for a human this board already knows, for the asks only a human may land."""

    code, body, err = call(["token", "issue", "--project", _PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a human token: {err}"
    return str(body["token"])


def _card(call: Callable, title: str) -> str:
    """A card in `kaban` declaring one verification command, as `card add` takes it."""

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            _PROJECT,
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


def _to_ready(call: Callable, key: str) -> None:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _claim(token: str, key: str) -> str:
    """Claim at the door and hand back the attempt id the board issued for the work."""

    answer = _call(token, "claim_task", {"card_key": key})
    assert answer.get("stage") == "in_progress", f"the card could not be claimed: {answer}"
    attempt = str(answer["attempt"])
    assert attempt, "the claim answered no attempt id"
    return attempt


def _door_close(
    token: str,
    attempt: str,
    *,
    pointers: Any = None,
    usage: Any = None,
    items: list | None = None,
) -> tuple[bool, dict | None, str]:
    """One close at the **door**, with whatever this test wants reported beside the verdict.

    The three-part answer is kept rather than unwrapped, because a close can be refused by
    the board *or* answered by the SDK's argument model, and the caller decides which of
    those it is asserting.
    """

    arguments: dict[str, Any] = {
        "attempt_id": attempt,
        "outcome": "success",
        "verification_results": items if items is not None else _HONEST,
    }
    if pointers is not None:
        arguments["pointers"] = pointers
    if usage is not None:
        arguments["usage"] = usage
    return _ask(token, "complete_attempt", arguments)


def _close_at_door(token: str, attempt: str, **report: Any) -> dict:
    """A door close this board is expected to accept: its body, loudly otherwise."""

    is_error, content, text = _door_close(token, attempt, **report)
    assert content is not None, f"the door closed `{attempt}` with no body: {text}"
    assert "error" not in content, f"the door refused a report it should take: {content}"
    assert str(content.get("status")) == "completed", f"the close did not close: {content}"
    assert not is_error, f"a completed close answered as an error call: {content}"
    return content


def _terminal_close(
    call: Callable, attempt: str, *, pointers: str | None = None, usage: str | None = None
) -> tuple[int, dict, str]:
    """One close at the **terminal**, taking the two blobs as its grammar takes them.

    `pointers`/`usage` arrive as the JSON **text** the flag carries, so a test can put a
    non-object in the flag and read what the parser answers, which is the whole point of
    the transport pins.
    """

    argv = ["attempt", "complete", attempt, "--outcome", "success"]
    argv += ["--verification", f"{_DECLARED}|ok|pytest: 3 passed"]
    if pointers is not None:
        argv += ["--pointers-json", pointers]
    if usage is not None:
        argv += ["--usage-json", usage]
    return call(argv)


def _store(statement: sa.TextClause, attempt: str, text: str) -> None:
    """One stored write into one attempt column, past every verb.

    Past every verb **on purpose**: no verb of this build damages or repairs these two
    columns, which is the not-built half of the card stated as a fact rather than a
    comment. The damaged state this file reads is therefore a stored write, exactly like
    `tests/test_attempt_column_refusal.py`, and the guard's answer is the only answer.
    """

    async def run() -> None:
        async with transaction() as conn:
            await conn.execute(statement, {"value": text, "attempt": attempt})

    asyncio.run(run())


def _stored(attempt: str) -> dict[str, str]:
    """The bytes the write path left in one attempt row, and its status.

    Storage is read here for one claim only — that a refused report stored nothing, byte
    for byte — and the columns are read as named text, never re-parsed.
    """

    async def run() -> dict[str, str]:
        async with readonly() as conn:
            found = (await conn.execute(_READ_ROW, {"attempt": attempt})).mappings().first()
        assert found is not None, f"the attempt row vanished: {attempt}"
        return {name: str(found[name]) for name in found}

    return asyncio.run(run())


def _history(call: Callable, key: str, *argv: str) -> list:
    """`attempt history`, answered: its rows, with a loud fail over a refusal."""

    code, body, err = call(["attempt", "history", "--card", key, *argv])
    assert code == 0, f"the terminal refused a history it should answer: {err}"
    assert isinstance(body, list), f"`attempt history` printed {body!r}, not a row array"
    return list(body)


def _door_history(token: str, key: str, **extra: int) -> list:
    """`get_attempts`, answered: its entries, with a loud fail over a refusal."""

    rows = _call(token, "get_attempts", {"card_key": key, **extra})["attempts"]
    return [dict(row) for row in rows]


def _settings() -> Any:
    """The card project's resolved settings: docs/09's deep-merge, not a test literal."""

    async def run() -> Any:
        async with readonly() as conn:
            return await resolve(conn, (await find_project(conn, _PROJECT)).id)

    return asyncio.run(run())


def _cap() -> int:
    """`limits.card_payload_tokens`, resolved per ask: never typed as a literal here."""

    return int(_settings().limits.card_payload_tokens)


def _over_cap(key: str = "transcript") -> dict:
    """An object whose stored JSON text is over the cap, sized **from** the cap.

    `count_tokens` is `ceil(chars / 4)` with no tokenizer injected (docs/09), so a value
    four times the cap plus a margin is over it by construction. Nothing here hard-codes a
    payload size, which is what lets the override test below move the cap and take this
    fixture with it.
    """

    return {key: "y" * (_cap() * 4 + 40)}


def _grammar_ask(board: str, argv: list[str]) -> tuple[int | str | None, str, str]:
    """A terminal ask whose argparse answer is readable rather than swallowed.

    conftest's `cli` returns (code, stdout, stderr) only when the call *returned*: a parser
    error raises `SystemExit` out of its redirects and the usage text — which is the whole
    answer for these two flags — leaves with the buffer. So this owns its redirects and
    hands back the `SystemExit`'s own code, the way `tests/test_card_list_filters.py` and
    `tests/test_card_update_cli.py` read it.
    """

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), pytest.raises(SystemExit) as stop:
        main(["--db", board, *argv])
    return stop.value.code, out.getvalue(), err.getvalue()


def test_a_reported_pointer_object_reads_back_at_both_doors(played, call) -> None:
    """The read this card owes: both blobs, at both doors, copied as stored.

    A card claimed and closed at the door reporting both objects. `attempt history
    --card` and `get_attempts` now each answer `pointers` and `usage`, keyed as docs/03
    names those columns, and the two doors are compared to **each other** on every key the
    terminal answers: one shared parse behind both (`reported_object` beside
    `reported_items`), so a reported object cannot mean two things depending on which door
    a client read it through.

    The copy is the rule being pinned, not the values: the key **order** the close stored
    comes back (neither door alphabetises a caller's object), the key **set** is the one
    that was sent (nothing from docs/04's sketch is filled in), and both doors answer the
    `summary` — the divergence KBN-54 settled on 2026-12-13, recorded here rather than
    left to be inferred from the pin that used to say the terminal kept no summary.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "reportbot", 2)
    key = _card(call, "a card whose attempt reports both objects")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    _close_at_door(worker, attempt, pointers=_POINTERS, usage=_USAGE)

    rows = _history(call, key)
    entries = _door_history(worker, key)
    assert [row["attempt"] for row in rows] == [attempt], rows
    assert len(entries) == 1, entries
    row, entry = rows[0], entries[0]

    for column, sent in ((_POINTERS_COLUMN, _POINTERS), (_USAGE_COLUMN, _USAGE)):
        assert row[column] == sent, f"the terminal did not copy `{column}` back: {row[column]}"
        assert entry[column] == sent, f"the door did not copy `{column}` back: {entry[column]}"
        assert list(row[column]) == list(sent), (
            f"the terminal re-ordered a stored `{column}`: {list(row[column])} vs {list(sent)}"
        )
        assert list(entry[column]) == list(sent), (
            f"the door re-ordered a stored `{column}`: {list(entry[column])} vs {list(sent)}"
        )
        assert set(row[column]) == set(sent), (
            f"the read invented or dropped a key of `{column}`: {row[column]}"
        )

    shared = {name: value for name, value in entry.items() if name in row}
    assert shared == row, f"the two doors answer one attempt differently: mcp={entry} cli={row}"
    # KBN-54 (2026-12-13) settled the divergence this pin used to record: one
    # caller-facing item, one field set, answered the same at every door that
    # answers the history — the terminal answers the `summary` too, not the MCP
    # door alone. The amendment is named in the commit body and the card comment.
    assert "summary" in entry and "summary" in row and set(entry) == set(row), (
        f"the two doors do not answer one field set: mcp={sorted(entry)} cli={sorted(row)}"
    )
    assert _door_history(human, key) == entries, (
        "the reviewer's door and the producer's door read different histories"
    )


def test_an_attempt_that_reported_neither_object_reads_the_declared_default(
    played, call
) -> None:
    """The other half of the copy rule: an absent blob reads the column's default.

    A close that reports neither object is the common case — most attempts file a verdict
    only. docs/03 declares `{}` as the default of both columns, so that is what both doors
    answer: not `""`, not `null`, not a key the door omits and leaves the client to guess.
    A read that returned the raw stored text for these columns would answer `""` or crash
    here, and the next caller would have to know which.
    """

    worker = _agent(call, "defaultbot", 2)
    key = _card(call, "a card whose attempt reported no pointers at all")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    _close_at_door(worker, attempt)

    assert _stored(attempt)["pointers"] == "{}", "the close stored other than the column default"
    assert _stored(attempt)["usage"] == "{}", "the close stored other than the column default"
    row = _history(call, key)[0]
    entry = _door_history(worker, key)[0]
    for column in (_POINTERS_COLUMN, _USAGE_COLUMN):
        assert row[column] == {}, f"the terminal answered `{column}` as {row[column]!r}"
        assert entry[column] == {}, f"the door answered `{column}` as {entry[column]!r}"


def test_the_door_that_dropped_usage_now_stores_the_same_bytes(played, call) -> None:
    """Acceptance: one `usage`, two doors, one row shape.

    Before this card the MCP tool took `pointers` and silently **dropped** `usage` — the
    SDK's argument model has no place for a key the handler never declared, so a door close
    reporting token counts answered `completed` and left the column at `{}`. That is the
    contradiction this card's second ruling closed in docs/06 and in the tool.

    The comparison is on the **bytes** the columns hold: the same `pointers` and `usage`
    filed at the terminal and at the door produce rows that are identical in every column
    this card covers, including the report measured above them. A door that re-keyed,
    re-ordered or dropped either blob fails here even if both doors *read* plausibly.
    """

    worker = _agent(call, "bytebot", 2)
    at_terminal, at_door = _card(call, "one report filed at the terminal"), _card(
        call, "the same report filed at the door"
    )
    for key in (at_terminal, at_door):
        _to_ready(call, key)

    first = _claim(worker, at_terminal)
    code, _body, err = _terminal_close(
        call,
        first,
        pointers=json.dumps(_POINTERS, ensure_ascii=False),
        usage=json.dumps(_USAGE, ensure_ascii=False),
    )
    assert code == 0, f"the terminal refused a report within the cap: {err}"
    second = _claim(worker, at_door)
    _close_at_door(worker, second, pointers=_POINTERS, usage=_USAGE)

    filed_at_terminal, filed_at_door = _stored(first), _stored(second)
    assert filed_at_terminal == filed_at_door, (
        f"one report left two different rows:\nterminal={filed_at_terminal}\ndoor={filed_at_door}"
    )
    assert filed_at_terminal["usage"] == json.dumps(_USAGE, ensure_ascii=False), (
        f"the stored `usage` is not the object it was sent as: {filed_at_terminal['usage']}"
    )
    assert filed_at_terminal["pointers"] == json.dumps(_POINTERS, ensure_ascii=False), (
        f"the stored `pointers` is not the object it was sent as: {filed_at_terminal['pointers']}"
    )
    assert _history(call, at_terminal)[0]["usage"] == _door_history(worker, at_door)[0]["usage"]


def test_an_over_cap_pointers_object_is_refused_at_both_doors_with_one_body(
    played, call
) -> None:
    """The cap this card adds for `attempt.pointers`, at both doors, as one body.

    `limits.card_payload_tokens` was one cap with three subjects before this card (docs/09
    now states five). A `pointers` object whose stored JSON text is over it answers
    `BUDGET` naming `subject`, `unit`, `cap` and `measured` — the four names every other
    subject's refusal carries — and the terminal's body and the door's body are compared to
    each other, because both calls reach the same `require_tokens` in `attempts.service`.

    The measurement is part of the rule: `measured` is the token count of the **JSON text
    the column would hold**, not of the caller's dict, so it is recomputed here the same way
    the service computes it and compared to the resolved cap, never to a number written in
    this file.
    """

    # Two actors, because neither ask closes: `limits.live_leases` allows one live lease
    # per actor, so one worker cannot hold both of these attempts at once. The cap refusal
    # keeping the lease is exactly the claim test 6 pins; here it only decides the cast.
    at_terminal_actor, at_door_actor = _agent(call, "wideptrterm", 2), _agent(
        call, "wideptrdoor", 2
    )
    wide = _over_cap()
    cap, blob = _cap(), json.dumps(wide, ensure_ascii=False)
    measured = count_tokens(blob)
    assert measured > cap, f"the fixture stopped being over the cap it reads: {measured} <= {cap}"

    first, second = _card(call, "a pointers blob too wide at the terminal"), _card(
        call, "the same pointers blob too wide at the door"
    )
    for key in (first, second):
        _to_ready(call, key)
    one, two = _claim(at_terminal_actor, first), _claim(at_door_actor, second)

    code, body, err = _terminal_close(call, one, pointers=blob)
    assert code != 0, f"the terminal stored an over-cap pointers blob: {body}"
    assert body == {}, f"a refused close printed a payload: {body}"
    at_terminal = _refusal_shape(_terminal_error(err))
    at_door = _refusal_shape(
        _door_error(
            at_door_actor,
            "complete_attempt",
            {
                "attempt_id": two,
                "outcome": "success",
                "verification_results": _HONEST,
                "pointers": wide,
            },
        )
    )
    assert at_terminal["code"] == "BUDGET", (
        f"an over-cap blob was answered without a name: {at_terminal}"
    )
    assert at_door == at_terminal, (
        f"the two doors answered one over-cap blob differently:\n{at_door}\n{at_terminal}"
    )
    assert at_terminal["details"] == {
        "subject": f"attempt.{_POINTERS_COLUMN}",
        "unit": "tokens",
        "cap": cap,
        "measured": measured,
    }, f"the refusal did not carry the four names a caller can act on: {at_terminal}"
    assert f"attempt.{_POINTERS_COLUMN}" in at_terminal["message"], at_terminal
    assert "legal" not in at_terminal, f"a cap refusal named legal moves: {at_terminal}"


def test_an_over_cap_usage_object_is_refused_and_its_sibling_still_fits(
    played, call
) -> None:
    """Two subjects, not one shared bucket.

    The same close carrying a `pointers` object that fits and a `usage` object that does
    not: the refusal names `attempt.usage`, and a close where both fit lands. Had the cap
    been applied to one column, or the two blobs measured together, this is where the
    wrong subject name would show up — and where a combined measure would refuse a report
    that each subject alone allows.

    Both doors again, bodies compared.
    """

    # One actor per card: the two refused asks leave both leases live (docs/06's rule), and
    # `limits.live_leases` allows each actor one.
    first_actor, second_actor, third_actor = (
        _agent(call, "usagebotterm", 2),
        _agent(call, "usagebotdoor", 2),
        _agent(call, "usagebotfit", 2),
    )
    wide = _over_cap("tokens_out")
    cap, blob = _cap(), json.dumps(wide, ensure_ascii=False)
    measured = count_tokens(blob)

    first, second = _card(call, "a usage blob too wide at the terminal"), _card(
        call, "the same usage blob too wide at the door"
    )
    for key in (first, second):
        _to_ready(call, key)
    one, two = _claim(first_actor, first), _claim(second_actor, second)

    code, body, err = _terminal_close(
        call, one, pointers=json.dumps(_POINTERS, ensure_ascii=False), usage=blob
    )
    assert code != 0, f"the terminal stored an over-cap usage blob: {body}"
    at_terminal = _refusal_shape(_terminal_error(err))
    at_door = _refusal_shape(
        _door_error(
            second_actor,
            "complete_attempt",
            {
                "attempt_id": two,
                "outcome": "success",
                "verification_results": _HONEST,
                "pointers": _POINTERS,
                "usage": wide,
            },
        )
    )
    assert at_terminal["details"] == {
        "subject": f"attempt.{_USAGE_COLUMN}",
        "unit": "tokens",
        "cap": cap,
        "measured": measured,
    }, f"the refusal named the wrong subject: {at_terminal}"
    assert at_door == at_terminal, (
        f"the two doors answered one over-cap `usage` differently:\n{at_door}\n{at_terminal}"
    )

    # The sibling that fits is not caught in it: a close with both blobs under the cap
    # completes, and both columns carry their bytes.
    third = _card(call, "a close where both blobs fit under the cap")
    _to_ready(call, third)
    three = _claim(third_actor, third)
    _close_at_door(third_actor, three, pointers=_POINTERS, usage=_USAGE)
    assert _stored(three)["usage"] == json.dumps(_USAGE, ensure_ascii=False)


def test_a_refused_report_stores_nothing_and_the_same_attempt_closes_afterwards(
    played, call
) -> None:
    """The half that makes a cap a refusal rather than a rewrite.

    Both refusals — `BUDGET` on `pointers` at the door, `BUDGET` on `usage` at the terminal
    — land on **one** attempt, and nothing about that attempt moved:

    * every column this card covers is **byte-identical** to what it was before the asks
      (read raw, because "nothing was stored" is not a claim any verb can answer);
    * the attempt is still `leased`, in the history's own row and in `attempt current`, so
      the actor holding it was not evicted by a refusal;
    * the **same `attempt_id`** then closes, with a report that fits, and *that* close is
      what puts the bytes in the columns.

    Nothing was truncated and no partial report survived: the refused payloads appear
    nowhere in the row even afterwards, and the two columns held the `{}` default the
    refused asks never wrote until the accepted close wrote their own bytes.
    """

    worker = _agent(call, "keepbot", 2)
    key = _card(call, "a card whose refused report stores nothing")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    before = _stored(attempt)
    wide_pointers, wide_usage = json.dumps(_over_cap(), ensure_ascii=False), json.dumps(
        _over_cap("tokens_out"), ensure_ascii=False
    )

    refused_at_door = _door_error(
        worker,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": _HONEST,
            "pointers": _over_cap(),
        },
    )
    assert refused_at_door["code"] == "BUDGET", refused_at_door
    code, body, err = _terminal_close(call, attempt, usage=wide_usage)
    assert code != 0, f"the terminal accepted an over-cap `usage`: {body}"
    assert _terminal_error(err)["code"] == "BUDGET", err

    assert _stored(attempt) == before, (
        f"a refused report stored part of what it measured:\nbefore={before}\n"
        f"after={_stored(attempt)}"
    )
    assert (before["pointers"], before["usage"]) == ("{}", "{}"), (
        f"a claimed attempt does not start at the declared default: {before}"
    )
    assert _history(call, key)[0]["status"] == "leased", "a refused close changed the row's state"
    code, current, err = call(["attempt", "current", "--project", _PROJECT, "--actor", "keepbot"])
    assert code == 0, f"the lease read refused: {err}"
    assert str(current.get("attempt")) == attempt, (
        f"the refused close released the lease: {current}"
    )

    closed = _close_at_door(worker, attempt, pointers=_POINTERS, usage=_USAGE, items=_HONEST)
    assert str(closed["attempt"]) == attempt, f"the same id no longer closes: {closed}"
    after = _stored(attempt)
    assert after["pointers"] == json.dumps(_POINTERS, ensure_ascii=False), after
    assert after["usage"] == json.dumps(_USAGE, ensure_ascii=False), after
    assert after["status"] == "completed", after
    assert wide_pointers not in after["pointers"] and wide_usage not in after["usage"], (
        f"an accepted close also wrote the payloads it had just refused: {after}"
    )


def test_a_non_object_at_the_terminal_is_argparse_usage_and_not_a_code(
    board, played, call
) -> None:
    """What the **terminal** really answers for a wrong outer kind, pinned as it is.

    `--pointers-json` and `--usage-json` are typed by `cli._json_object`, which parses the
    text and then refuses anything that is not a dict. So no non-object reaches the
    service through this door, and the answer is argparse's usage text and exit 2 — **not**
    `MALFORMED_ARGUMENT`, and no refusal body on stderr. A test written against the code the
    service holds would fail here, and a service refusal invented to match the docs would
    be unreachable; this file states the asymmetry instead of hiding it.

    Nothing is stored and the attempt stays leased, which is the part of the claim both
    doors share: a wrong-kinded ask writes nothing.
    """

    worker = _agent(call, "kindbot", 2)
    key = _card(call, "a card whose terminal close is asked a non-object")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    before = _stored(attempt)

    for flag, payload in (
        ("--pointers-json", '["not","an","object"]'),
        ("--usage-json", '"a word"'),
        ("--pointers-json", "7"),
        ("--pointers-json", "true"),
    ):
        code, out, err = _grammar_ask(
            board,
            [
                "attempt",
                "complete",
                attempt,
                "--outcome",
                "success",
                "--verification",
                f"{_DECLARED}|ok|pytest: 3 passed",
                flag,
                payload,
            ],
        )
        assert code == 2, f"the parser answered a non-object with exit {code}: {err}"
        assert not out.strip(), f"a refused parser ask printed a payload: {out}"
        assert "usage:" in err and "attempt complete" in err, (
            f"the parser answered with something other than usage text: {err}"
        )
        assert "must be a JSON object" in err, f"the parser did not name the kind: {err}"

    assert _stored(attempt) == before, "a wrong-kinded ask stored something anyway"
    assert _history(call, key)[0]["status"] == "leased"


def test_a_non_object_at_the_door_is_the_sdk_answer_and_not_a_code(played, call) -> None:
    """What the **door** really answers for a wrong outer kind, pinned as it is.

    MCP SDK 2.3.0 validates tool arguments against the model it builds from the handler
    signature, so a `pointers` arriving as a list never reaches `complete_attempt`'s body:
    the call comes back `is_error` with **no structured content** and the SDK's own
    `dict_type` validation prose. Like the terminal, this door answers no docs/06 code,
    because the service never saw the ask — and unlike the terminal, the failure carries no
    usage text and no exit code.

    The same holds for a number and a boolean, and the `usage` argument this card added is
    typed the same way as `pointers`: one rule, both blobs, both doors. Nothing is stored,
    and the attempt stays leased.
    """

    worker = _agent(call, "doorbot", 2)
    key = _card(call, "a card whose door close is asked a non-object")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    before = _stored(attempt)

    # `sibling` keeps the *other* blob a legal object in the same call, so what fails here
    # is the one argument under test and not the ask's shape.
    for column, wrong, sibling in (
        (_POINTERS_COLUMN, ["not", "an", "object"], {"usage": _USAGE}),
        (_USAGE_COLUMN, 7, {"pointers": _POINTERS}),
        (_POINTERS_COLUMN, True, {}),
    ):
        reported: dict[str, Any] = {column: wrong} | sibling
        is_error, content, text = _door_close(worker, attempt, **reported)
        assert is_error, f"the door took a wrong-kinded `{column}`: {content}"
        assert content is None, f"the SDK's argument answer carried a structured body: {content}"
        assert "dict_type" in text and "valid dictionary" in text, (
            f"the door answered a non-object with something other than the SDK's text: {text}"
        )
        assert column in text, f"the SDK's answer did not name the argument: {text}"

    assert _stored(attempt) == before, "a wrong-kinded door ask stored something anyway"
    assert _history(call, key)[0]["status"] == "leased"
    closed = _close_at_door(worker, attempt, pointers=_POINTERS, usage=_USAGE)
    assert str(closed["status"]) == "completed", closed


def test_the_service_below_both_doors_names_the_column_and_the_kind_it_found(
    played, call
) -> None:
    """The guard itself, asked where it actually runs: under both doors, in one call.

    Neither door of this build can produce the ask (the pins above say why), so this test
    does not pretend one did — it calls `attempts.service.complete`, the single write path
    both doors share, with a list in `pointers` and a word in `usage`, and pins the body
    docs/06 states: `MALFORMED_ARGUMENT`, the code `complete_attempt` already used for a
    bad report item, `details` naming the `column` and the `found` kind in the words
    `cards.columns.kind_word` already had for the read guard — one vocabulary for one fact.

    The refusal lands **before** the row closes and before any part of the report is
    stored: the attempt is still leased afterwards, and a close that fits still closes it.
    The inner keys are not asked at any of this: an object holding anything is stored.
    """

    worker = _agent(call, "servicebot", 2)
    key = _card(call, "a card whose service close is asked a non-object")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    before = _stored(attempt)

    async def _refuse(column: str, wrong: Any) -> dict:
        async with transaction() as conn:
            try:
                if column == _POINTERS_COLUMN:
                    await complete(
                        conn,
                        attempt_ref=attempt,
                        outcome="success",
                        verification_results=_HONEST,
                        pointers=wrong,  # type: ignore[arg-type]
                    )
                else:
                    await complete(
                        conn,
                        attempt_ref=attempt,
                        outcome="success",
                        verification_results=_HONEST,
                        usage=wrong,  # type: ignore[arg-type]
                    )
            except Rejected as exc:
                # The same renderer the REST door hands its 403 body to, so what this test
                # asserts is the body a caller would read, not the exception's internals.
                return dict(render_refusal(exc)["error"])
            return {}

    at_pointers = _refusal_shape(asyncio.run(_refuse(_POINTERS_COLUMN, [1, 2])))
    at_usage = _refusal_shape(asyncio.run(_refuse(_USAGE_COLUMN, "a word")))
    for column, body, found in (
        (_POINTERS_COLUMN, at_pointers, "an array"),
        (_USAGE_COLUMN, at_usage, "a string"),
    ):
        assert body["code"] == MALFORMED_ARGUMENT, (
            f"the service answered a wrong-kinded `{column}` without the named code: {body}"
        )
        assert body["details"] == {"column": column, "found": found}, (
            f"the service did not name the column and the kind it found: {body}"
        )
        assert "legal" not in body, f"a guard on an argument named legal moves: {body}"
    assert at_pointers["details"] != at_usage["details"], (
        "one guard answered two columns with the same names"
    )

    assert _stored(attempt) == before, "the service stored part of a refused report"
    closed = _close_at_door(worker, attempt, pointers=_POINTERS, usage=_USAGE)
    assert str(closed["status"]) == "completed", closed
    assert _stored(attempt)["pointers"] == json.dumps(_POINTERS, ensure_ascii=False)


def test_undecodable_pointers_refuse_the_whole_history_at_both_doors(played, call) -> None:
    """The read that hands a blob out has to be able to read it (KBN-60, widened).

    `pointers` holds text that will not parse. The history is one scan over three columns
    of the card's attempt rows, so this refuses the **whole** history at both doors with
    `MALFORMED_COLUMN` — no partial list, no row missing quietly, no second code — and the
    pair names `card`, `column` and `attempt`, the three names KBN-60 gave an attempt
    column, now with `column` able to say `pointers` instead of only the report.

    `--limit 1` at the terminal and `limit: 1` at the door answer the refusal an uncut read
    answers: the guard runs before any cut, and all three bodies are compared to each other.
    """

    worker = _agent(call, "dampptr", 2)
    key, attempt = _closed_with_damage(
        worker, call, _PLANT_POINTERS, _BAD_POINTERS, _POINTERS_COLUMN
    )

    uncut = _terminal_error(call(["attempt", "history", "--card", key])[2])
    cut = _terminal_error(call(["attempt", "history", "--card", key, "--limit", "1"])[2])
    at_door = _refusal_shape(_door_error(worker, "get_attempts", {"card_key": key}))
    cut_at_door = _refusal_shape(_door_error(worker, "get_attempts", {"card_key": key, "limit": 1}))
    assert uncut["code"] == "MALFORMED_COLUMN", (
        f"the history answered undecodable `pointers` as a result: {uncut}"
    )
    assert cut == uncut == at_door == cut_at_door, (
        f"the radius of the damage refusal moved with the cut or the door:\n{cut}\n{at_door}"
    )
    assert uncut["details"] == {
        "malformed": [{"card": key, "column": _POINTERS_COLUMN, "attempt": attempt}],
        "count": 1,
    }, f"the refusal did not name the damaged column of the attempt: {uncut}"


def test_one_row_damaged_in_two_columns_is_named_twice_and_count_counts_entries(
    played, call
) -> None:
    """The sentence docs/06-conventions gained: the radius moved **by column**.

    Two attempts of one card. The older has undecodable `usage`; the newer has
    undecodable text in **both** `pointers` and `usage`. One scan, one refusal, and the
    `malformed` list carries **three** pairs for **two** rows: an attempt appears once per
    unreadable column of it, and `count` is the length of that list rather than the number
    of rows it came from.

    The order is the one that doc states — card key, then column, then attempt id. That is
    why the `pointers` pair leads although its row is the **newer** attempt, and why the two
    `usage` pairs follow in attempt order: the ids are sorted here rather than assumed to
    be, so the pin is the order and not the clock. Both doors again, bodies compared.
    """

    worker = _agent(call, "twocolbot", 2)
    key = _card(call, "a card whose attempts hold two unreadable columns")
    _to_ready(call, key)
    older = _claim(worker, key)
    _close_at_door(worker, older)
    _store(_PLANT_USAGE, older, _OTHER_BAD)
    moved = _call(worker, "move_stage", {"card_key": key, "to": "ready", "reason": "a retry"})
    assert str(moved.get("stage")) == "ready", f"the card did not come back to ready: {moved}"
    newer = _claim(worker, key)
    _close_at_door(worker, newer)
    _store(_PLANT_POINTERS, newer, _BAD_POINTERS)
    _store(_PLANT_USAGE, newer, _OTHER_BAD)
    assert older != newer, "two attempt rows are the question this pin asks"

    usage_pairs = [
        {"card": key, "column": _USAGE_COLUMN, "attempt": attempt}
        for attempt in sorted((older, newer))
    ]
    expected = [{"card": key, "column": _POINTERS_COLUMN, "attempt": newer}, *usage_pairs]
    uncut = _terminal_error(call(["attempt", "history", "--card", key])[2])
    at_door = _door_error(worker, "get_attempts", {"card_key": key})
    assert uncut == at_door, f"the doors answered one scan differently:\n{at_door}\n{uncut}"
    assert uncut["details"] == {"malformed": expected, "count": 3}, (
        f"the scan counted rows instead of damaged columns: {uncut}"
    )
    assert len({pair["attempt"] for pair in expected}) == 2, expected


def test_the_review_gate_consults_one_column_and_lands_over_a_damaged_pointers(
    played, call
) -> None:
    """The scan grew; the gate's consult did not, and that is membership stated.

    The `review_queue` gate reads exactly one thing about one attempt row: its
    `verification_results`. Widening the **history** to three columns must not have widened
    the gate — a card whose pointers text is unreadable but whose report reads cleanly still
    enters `review_queue`, at both doors, and the history of that same card still refuses.

    Without this pin the widened doc sentence would be the only thing saying the two asks
    have different radii, and a later reader could not tell a widening from a drift.
    """

    worker = _agent(call, "gatekeep", 2)
    by_door, _first = _closed_with_damage(
        worker, call, _PLANT_POINTERS, _BAD_POINTERS, "pointers"
    )
    by_terminal, _second = _closed_with_damage(
        worker, call, _PLANT_USAGE, _OTHER_BAD, "usage"
    )

    moved = _call(
        worker, "move_stage", {"card_key": by_door, "to": "review_queue", "reason": "gate"}
    )
    assert str(moved.get("stage")) == "review_queue", (
        f"the gate refused a move over a column it never reads: {moved}"
    )
    code, body, err = call(
        [
            "card",
            "move",
            by_terminal,
            "--to",
            "review_queue",
            "--actor",
            "gatekeep",
            "--reason",
            "gate",
        ]
    )
    assert code == 0, f"the terminal gate refused over an unreadable attempt blob: {err}"
    assert str(body["stage"]) == "review_queue", body

    for key in (by_door, by_terminal):
        refused = _door_error(worker, "get_attempts", {"card_key": key})
        assert refused["code"] == "MALFORMED_COLUMN", (
            f"a stage move repaired an attempt column no verb writes: {refused}"
        )


def test_a_green_walk_reports_both_objects_and_a_human_door_ends_the_card(
    played, call
) -> None:
    """The direction a guard must never block: an honest run, both blobs, the whole road.

    Claim at the door, close at the door with a verdict and both pointer objects, the
    history answering both keys at both doors, the producer moving the card to
    `review_queue` on its own honest report, and the **human door** landing the two moves
    only a human may land (docs/02's reviewer rule) after the branch ledger says merged.

    A cap or a kind guard that reached the healthy as well as the damaged fails here, and
    so does a read that lost one of the keys on the way through the walk. Nothing about
    this walk is a fixture for a defect: it is the road the board is for.
    """

    owner = str(played["tokens"]["kaban"])
    worker = _agent(call, "greenbot", 2)
    reviewer = _human_token(call, "nadia")
    key = _card(call, "a card walked end to end with both blobs reported")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    _close_at_door(worker, attempt, pointers=_POINTERS, usage=_USAGE)

    row = _history(call, key)[0]
    entry = _door_history(worker, key)[0]
    assert row["pointers"] == entry["pointers"] == _POINTERS, (row, entry)
    assert row["usage"] == entry["usage"] == _USAGE, (row, entry)

    moved = _call(
        worker, "move_stage", {"card_key": key, "to": "review_queue", "reason": "gate"}
    )
    assert str(moved.get("stage")) == "review_queue", f"the gate refused an honest report: {moved}"

    # The branch carries this card's namespace (docs/06's `branch link` rule), and the
    # `done` gate reads the ledger rather than a repository (07-git-integration).
    branch = f"kaban/{key}-green-walk"
    code, linked, err = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0, f"the board refused the branch link: {err}"
    assert linked["status"] == "open"
    code, reported, err = call(
        ["branch", "report", key, branch, "merged", "271eebf", "--actor", "llipox"]
    )
    assert code == 0, f"the board refused the branch report: {err}"
    assert reported["status"] == "merged" and reported["head_sha"] == "271eebf", reported

    reviewed = _call(
        reviewer, "move_stage", {"card_key": key, "to": "in_review", "reason": "maintainer"}
    )
    assert str(reviewed.get("stage")) == "in_review", f"a human door refused review: {reviewed}"
    done = _call(reviewer, "move_stage", {"card_key": key, "to": "done", "reason": "merged"})
    assert str(done.get("stage")) == "done", f"a human door refused the close: {done}"
    assert _door_history(owner, key)[0]["pointers"] == _POINTERS, (
        "the reviewer's history lost the pointers the producer filed"
    )


def test_the_cap_is_the_resolved_number_and_no_new_key_joined(
    played, call, monkeypatch
) -> None:
    """No new setting key, and the cap is the resolved one rather than a constant.

    Two halves of the same rule, both stated by docs/09:

    * `Limits` gained no field for either blob — `card_payload_tokens` is the cap that grew
      a subject, not a cap that was invented — and the models stay closed, so a key nobody
      declared fails loudly at the door that reads settings instead of being ignored;
    * the number a refusal prints is the **resolved** number, moved through docs/09's chain
      one token under this payload's own measure. The same bytes are then refused, and one
      token higher they are stored — the payload never changed, only the bound did, which is
      exactly what a service holding a literal could not do. `measured` is identical in both
      answers, because the measurement did not move.
    """

    default = _cap()
    named = set(Limits.model_fields)
    assert not [key for key in named if "pointer" in key or "usage" in key], (
        f"a new setting key joined instead of a new subject: {sorted(named)}"
    )
    assert "card_payload_tokens" in named, sorted(named)
    with pytest.raises(ValidationError):
        Limits.model_validate({"attempt_pointers_tokens": default})

    worker = _agent(call, "capread", 2)
    key = _card(call, "a card whose cap comes from the resolved settings")
    _to_ready(call, key)
    attempt = _claim(worker, key)

    payload = {
        "transcript": "y" * (default * 2 + 40),
        "branch": "kaban/KBN-63-attempt-report-caps",
    }
    blob = json.dumps(payload, ensure_ascii=False)
    measured = count_tokens(blob)
    assert measured < default, f"the fixture is not under the cap it reads: {measured} >= {default}"

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(measured - 1))
    assert _cap() == measured - 1, f"the resolved cap did not move with the setting: {_cap()}"
    code, body, err = _terminal_close(call, attempt, pointers=blob)
    assert code != 0, f"the service used a cap of its own: {body}"
    refused = _terminal_error(err)
    assert refused["code"] == "BUDGET", refused
    assert refused["details"] == {
        "subject": f"attempt.{_POINTERS_COLUMN}",
        "unit": "tokens",
        "cap": measured - 1,
        "measured": measured,
    }, f"the refusal printed a cap this board never set: {refused}"
    assert _stored(attempt)["pointers"] == "{}", "the refused ask stored its payload anyway"

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(measured))
    closed = _close_at_door(worker, attempt, pointers=payload)
    assert str(closed["status"]) == "completed", f"the same bytes at one token higher: {closed}"
    assert _stored(attempt)["pointers"] == blob, "the accepted close did not store these bytes"


def _closed_with_damage(
    worker: str, call: Callable, statement: sa.TextClause, text: str, column: str
) -> tuple[str, str]:
    """One card claimed, closed honestly at the door, then damaged at one column.

    The damage sits on a row the **write path** produced, so the state under test is the one
    that can really exist in a file: a close stored the column, and something after the
    close — a hand in the file, the way a row went bad in production for KBN-52 — left text
    that will not parse. Returns the card key and the attempt whose column was damaged.
    """

    key = _card(call, f"a card whose {column} text will not parse")
    _to_ready(call, key)
    attempt = _claim(worker, key)
    _close_at_door(worker, attempt, pointers=_POINTERS, usage=_USAGE)
    _store(statement, attempt, text)
    return key, attempt
