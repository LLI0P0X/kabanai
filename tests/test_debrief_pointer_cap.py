"""KBN-65: the `pointers` a debrief files meets the close's two asks, **before** the routing.

`attempts.pointers` has two write paths. KBN-63 guarded the first one
(`attempts.service.complete`, reached by `complete_attempt` at both doors): an outer-kind
guard, and a width measured against `limits.card_payload_tokens` under the subject
`attempt.pointers`. The second path — `attempts.service.post_debrief`, reached by the MCP tool
`post_debrief` and by the terminal's `attempt debrief` — wrote that column with a bare
`json.dumps`: no size ask, no shape ask, and inside the one transaction that also closes the
attempt, publishes `attempt.debriefed`, moves the card per docs/02's routing table, creates or
reuses the `infra-fix` card, links `blocked_by`, and raises `min_level` when the level budget
is exhausted. So a run could file a 200 KB `pointers` as its failure report and get an
escalation and a payload line out of it, and a `pointers` holding a list landed in a column
docs/03 types as an object — the same column `cards.service._debrief_line` then parses bare to
render a card's `PREVIOUS ATTEMPTS` line.

The rules docs/06 (`post_debrief` row, the `MALFORMED_ARGUMENT` service case, 06-conventions)
and docs/09 now state, and which the board owner ruled for this card, are what this file pins:

* **one column, one subject name, one guard** — the debrief's `pointers` is asked the same two
  things as the close's, under the same names: `MALFORMED_ARGUMENT` with `details` naming
  `column` and `found` (the `cards.columns.kind_word` vocabulary the read guard already used),
  and `BUDGET` carrying `subject`/`unit`/`cap`/`measured` with `subject == "attempt.pointers"`.
  No second name was invented for one column, and no new setting key joined: the cap is the
  existing `limits.card_payload_tokens`, resolved per ask, and one test moves that setting to
  show the refusal follows the setting and not a constant.
* **extracted, not copied** — both write paths call one function
  (`attempts.service._require_object`), so the pin here is not "a guard exists in each" but
  **identity**: the same over-cap object, and the same list, handed to `complete` and to
  `post_debrief` for one attempt answer **one identical body**, message included. Two copies of
  a rule agree today and drift later, and the body a caller reads is the only surface where
  drift shows.
* **placement is the card** — both asks run before `close_attempt`, so a refused report writes
  none of the escalation: the attempt row is byte-identical to what the claim left, in every
  column the debrief writes; it is still `leased` and the lease is still live; no
  `attempt.debriefed` row reaches the feed; the card is still `in_progress`; no `infra-fix`
  card appears in the project's listing; no `blocked_by` link exists; `min_level` did not move;
  and the failure count the budget is derived from did not grow. Then the **same
  `attempt_id`** files again with a `pointers` that fits, and *that* call is what closes the
  attempt, publishes the event, moves the card, writes the infra-fix card and links it. A
  control walk lands two real failures and watches `min_level` move, which is what makes the
  unchanged-level pins evidence instead of an artifact of a bump that never happens anywhere.
* **the render stays** — this card adds no read guard in front of a payload line, so a debrief
  that passes the two asks still reaches `card show --payload` and `get_card` through the
  untouched bare parse, and both doors read the column back.
* **what the doors really answer** — neither door of this build can hand the service a wrong
  outer kind: the terminal types `--pointers-json` in argparse (usage text, exit 2, **no
  refusal body**), and the MCP door types `pointers` in the SDK's argument model (`is_error`,
  the SDK's own prose, **no structured body** at all). A missing `pointers` is answered the same
  way at the door — required there because docs/06 lists it without a `?` — while the
  terminal's flag is optional and its omission leaves the column at docs/03's `{}`. That
  divergence in **requiredness** is recorded, not reconciled (KBN-54's family), so these pins
  state both grammars as they are rather than asserting a service code no door can emit.

What this file deliberately does **not** pin: the *inner* keys of `pointers` (KBN-64's question
— `{"anything": 1}` is stored exactly as sent), the repair verbs for a damaged column (KBN-49,
declared and refused), the `attempt.summary` cap (untouched; pinned here only to show it was
not moved and still speaks first), any read guard in front of `_debrief_line`, and requiredness
parity between the doors. `tests/test_attempt_report_subject_caps.py` owns the close's half of
these columns and is unchanged by this card; `tests/test_infra_fix_scan_guard.py` owns the
KBN-59 rule that a refused env escalation erases nothing, which is the sentence this card
reuses for a new refusal reason. Caps, counts, titles and budgets are read from resolved
settings (`projects.service.resolve`), never typed as literals here, and "nothing was stored"
is read from the row raw, because no board verb can carry that claim. Both doors run against one
board per test, and refusal bodies are compared to **each other**, never to wording copied out
of the docs. Every test is synchronous: the CLI verbs own their event loop, so door and service
calls are wrapped, not awaited.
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
from kabanai.modules.attempts.service import complete, failures_at_level
from kabanai.modules.attempts.service import post_debrief as file_debrief
from kabanai.modules.cards.service import find_card
from kabanai.modules.projects.service import find_project, resolve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import ValidationError

#: The project these tests build on: the one the `played` fixture owns.
_PROJECT = "kaban"

#: The pointer object a debrief files when it fits: docs/03's column vocabulary, in a
#: deliberately **unsorted** key order, with the `transcript` key the payload renderer looks
#: for by name.
_POINTERS = {
    "transcript": "runs/KBN-65/transcript.jsonl",
    "branch": "kaban/KBN-65-debrief-pointer-cap",
    "commits": ["7e91a85"],
}

#: The verification report `complete_attempt` files, so the close half of the identity pins and
#: the render pins run against a card that really declares this command.
_HONEST = [{"cmd": "uv run pytest -q", "ok": True, "output_ref": "pytest: 3 passed"}]

#: A summary that fits its own cap. This card does not touch that cap; every ask here that is
#: about `pointers` has to leave the summary refusal out of the way rather than trip it.
_SUMMARY = "the runner has no network, so every gate dies before it runs"

#: The bytes a debrief would have written, read raw. This is the only place a test looks at
#: storage, and only for the claim no verb can carry: that a refused debrief stored **nothing**
#: — in any of the columns the debrief writes, not only in `pointers`.
_READ_ROW = sa.text(
    "select status, outcome, failure_class, summary, suggestion, pointers, usage "
    "from attempts where id = :attempt"
)


async def _wire(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None, str]:
    """One tool call over the wire, with all three halves of the answer kept.

    `is_error` and `structured_content` alone cannot tell a board refusal from the SDK's own
    tool-argument answer: both arrive as a failed call, and only the **text** says which one
    spoke. That difference is the whole content of the two transport pins below.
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

    A missing body is a failure, not a pass: the SDK's argument answer arrives with no
    structured content, so a test that wanted a board code would otherwise read the absence of
    a body as agreement.
    """

    is_error, content, text = _ask(token, tool, arguments)
    assert content is not None, (
        f"the door answered `{tool}` with no refusal body at all: is_error={is_error} {text}"
    )
    assert "error" in content, f"the door answered success where a refusal was due: {content}"
    return dict(content["error"])


def _refusal_shape(body: dict) -> dict:
    """A refusal body carries the transport's names and no rows of its own."""

    assert set(body) <= {"code", "message", "legal", "details"}, (
        f"a refusal body answered other keys: {body}"
    )
    return body


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err, f"the terminal leaked a traceback:\n{err}"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return _refusal_shape(dict(body["error"]))


def _agent(call: Callable, name: str, level: int) -> tuple[str, str]:
    """A level-`level` agent of this board: its name and the token that reaches the project.

    Both halves come back because writes are attributed to the **name** while door asks carry
    the **token**, and the level is what the derived budget counts against — so a test that
    guessed a level would be pinning a number it never read.
    """

    code, _body, err = call(["agent", "add", name, "--project", _PROJECT, "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", _PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return name, str(body["token"])


def _card(call: Callable, title: str) -> str:
    """A card in `kaban` declaring one verification command, as `card add` takes it.

    The declaration matters even for a card that will only ever be debriefed: a card with no
    verification is a different shape of row, and the render pins below read the whole
    `PREVIOUS ATTEMPTS` section off this card.
    """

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
            "uv run pytest -q|the card's own check",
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


def _debrief_at_door(
    token: str,
    attempt: str,
    *,
    failure_class: str = "env",
    summary: str = _SUMMARY,
    pointers: Any = _POINTERS,
    omit: bool = False,
) -> tuple[bool, dict | None, str]:
    """One debrief at the **door**, keeping all three halves of the answer.

    `omit=True` is the missing-argument ask docs/06 says this door answers: `pointers` is
    declared without a `?`, so the key is left out of the arguments rather than sent as `None`,
    which is a caller that named a value of its own.
    """

    arguments: dict[str, Any] = {
        "attempt_id": attempt,
        "failure_class": failure_class,
        "summary": summary,
    }
    if not omit:
        arguments["pointers"] = pointers
    return _ask(token, "post_debrief", arguments)


def _door_debrief(token: str, attempt: str, **ask: Any) -> dict:
    """A door debrief this board is expected to accept: its body, loudly otherwise."""

    _is_error, content, text = _debrief_at_door(token, attempt, **ask)
    assert content is not None, f"the door debriefed `{attempt}` with no body: {text}"
    assert "error" not in content, f"the door refused a debrief it should take: {content}"
    return content


def _debrief_at_terminal(
    call: Callable,
    attempt: str,
    *,
    failure_class: str = "env",
    summary: str = _SUMMARY,
    pointers: str | None = None,
) -> tuple[int, dict, str]:
    """One debrief at the **terminal**, taking `--pointers-json` as its grammar takes it.

    `pointers` is the JSON **text** the flag carries, so a test can put a non-object in the flag
    and read what the parser answers — and leave the flag out entirely, which is the half of the
    divergence this card records instead of reconciling.
    """

    argv = ["attempt", "debrief", attempt, "--class", failure_class, "--summary", summary]
    if pointers is not None:
        argv += ["--pointers-json", pointers]
    return call(argv)


def _terminal_debrief_landed(call: Callable, attempt: str, *, failure_class: str) -> dict:
    """A terminal debrief this board must accept, filed with a `pointers` that fits."""

    code, body, err = _debrief_at_terminal(
        call,
        attempt,
        failure_class=failure_class,
        pointers=json.dumps(_POINTERS, ensure_ascii=False),
    )
    assert code == 0, f"the terminal refused a debrief it should take: {err}"
    assert str(body["status"]) == "failed", f"the debrief did not close the attempt: {body}"
    return body


def _grammar_ask(board: str, argv: list[str]) -> tuple[int | str | None, str, str]:
    """A terminal ask whose argparse answer is readable rather than swallowed.

    conftest's `call` returns (code, stdout, stderr) only when the call *returned*; a parser
    error raises `SystemExit` out of its redirects, and the usage text — which is the whole
    answer for `--pointers-json` — leaves with the buffer.
    """

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), pytest.raises(SystemExit) as stop:
        main(["--db", board, *argv])
    return stop.value.code, out.getvalue(), err.getvalue()


def _stored(attempt: str) -> dict[str, str]:
    """The bytes the write path left in one attempt row, beside its verdict columns.

    Storage is read for one claim only — that a refused debrief stored nothing, byte for byte,
    in **every** column the debrief writes — and the columns are read as named text, never
    re-parsed.
    """

    async def run() -> dict[str, str]:
        async with readonly() as conn:
            found = (await conn.execute(_READ_ROW, {"attempt": attempt})).mappings().first()
        assert found is not None, f"the attempt row vanished: {attempt}"
        return {name: str(found[name]) for name in found}

    return asyncio.run(run())


def _feed(call: Callable) -> list[dict]:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", _PROJECT])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return [dict(row) for row in rows]


def _history(call: Callable, key: str) -> list[dict]:
    """Every attempt row this board can name for one card (`attempt history`, newest first)."""

    code, rows, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the board refused its own history: {err}"
    return [dict(row) for row in rows]


def _door_history(token: str, key: str) -> list[dict]:
    """`get_attempts`, answered: its entries, with a loud fail over a refusal."""

    return [dict(row) for row in _call(token, "get_attempts", {"card_key": key})["attempts"]]


def _lease(call: Callable, actor: str) -> Any:
    """The actor's live lease, or `{"lease": None}` (`attempt current`)."""

    code, body, err = call(["attempt", "current", "--project", _PROJECT, "--actor", actor])
    assert code == 0, f"the board refused its own lease read: {err}"
    return body


def _field(call: Callable, key: str, name: str) -> Any:
    """One field of a card, read off the compact `card show` projection."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the compact projection refused a card it can read: {err}"
    return body[name]


def _listing(call: Callable) -> list[str]:
    """Every key this project's unfiltered listing answers, **sorted**.

    This is the read that can ask "did an `infra-fix` card appear?" while a label-filtered
    sibling cannot: the compact row parses no JSON column (docs/06 `list_cards`, KBN-50).
    Sorted, because the listing's order follows the queue's stage and act order and a landed
    debrief moves a card: which keys exist is this card's question, in what order they answer is
    not.
    """

    code, rows, err = call(["card", "list", "--project", _PROJECT, "--limit", "50"])
    assert code == 0, f"the unfiltered listing refused over a column it never reads: {err}"
    assert isinstance(rows, list), f"`card list` printed {rows!r}, not a row array"
    return sorted(str(row["key"]) for row in rows)


def _links(token: str, key: str) -> list[dict]:
    """One card's link rows, through the exact view docs/06 types them in."""

    return [dict(row) for row in _call(token, "get_card_raw", {"card_key": key})["links"]]


def _settings() -> Any:
    """The card project's resolved settings: docs/09's deep-merge, not a test literal."""

    async def run() -> Any:
        async with readonly() as conn:
            return await resolve(conn, (await find_project(conn, _PROJECT)).id)

    return asyncio.run(run())


def _cap() -> int:
    """`limits.card_payload_tokens`, resolved per ask: never typed as a literal here.

    The subject `attempt.pointers` is measured under this cap at the close since KBN-63 and at a
    debrief since this card, so both halves of the identity pin read this one number.
    """

    return int(_settings().limits.card_payload_tokens)


def _summary_cap() -> int:
    """`limits.debrief_summary_tokens`: the cap this card leaves alone, read as resolved."""

    return int(_settings().limits.debrief_summary_tokens)


def _budget() -> int:
    """`escalation.attempt_budget_per_level`, resolved: the number the bump is derived on."""

    return int(_settings().escalation.attempt_budget_per_level)


def _infra_title() -> str:
    """The title the routing gives the card it creates: `guidance.infra_fix_title`."""

    return str(_settings().guidance.infra_fix_title)


def _over_cap(key: str = "transcript") -> dict:
    """An object whose stored JSON text is over the cap, sized **from** the cap.

    `count_tokens` is `ceil(chars / 4)` with no tokenizer injected (docs/09), so a value four
    times the cap plus a margin is over it by construction. Nothing here hard-codes a payload
    size, which is what lets the resolved-cap test below move the cap and take this fixture with
    it.
    """

    return {key: "y" * (_cap() * 4 + 40)}


def _over_summary() -> str:
    """A summary over `limits.debrief_summary_tokens`, sized from that resolved cap."""

    return "u" * (_summary_cap() * 4 + 40)


def _failures(key: str, level: int) -> int:
    """The failure count the escalation budget is derived from, for one card and level.

    This is not a test reaching into a private helper: `failures_at_level` is the query docs/02's
    attempt budget *is* — the board holds no counter column — so "a refused escalation left
    nothing behind" is exactly "the count this query answers did not move". Read-only, and read
    beside the `min_level` a board verb answers, so a pin here is a pin on the number **and** on
    the move that number would have caused.
    """

    async def run() -> int:
        async with readonly() as conn:
            card = await find_card(conn, key)
            return await failures_at_level(conn, card_id=card.id, level=level)

    return asyncio.run(run())


def _service_refusal(verb: str, attempt: str, reported: Any) -> dict:
    """One write path called **directly**, and the body its refusal would be rendered as.

    Neither door of this build can hand the service a wrong outer kind — the two transport pins
    below say why — so these tests do not pretend one did. `render_refusal` is the same renderer
    the REST door hands its 403 body to, so what is compared is the body a caller reads. Both
    verbs are called on **one** attempt: each refusal leaves it leased, so the pair of answers is
    about the same row, which is what makes the comparison a statement about the rules rather
    than about two different situations.
    """

    async def run() -> dict:
        async with transaction() as conn:
            try:
                if verb == "complete":
                    await complete(
                        conn,
                        attempt_ref=attempt,
                        outcome="success",
                        verification_results=_HONEST,
                        pointers=reported,
                    )
                else:
                    await file_debrief(
                        conn,
                        attempt_ref=attempt,
                        failure_class="env",
                        summary=_SUMMARY,
                        pointers=reported,
                    )
            except Rejected as exc:
                return dict(render_refusal(exc)["error"])
            return {}

    return _refusal_shape(asyncio.run(run()))


def test_an_over_cap_debrief_pointer_is_refused_by_name_at_both_doors(played, call) -> None:
    """The cap this card adds for the debrief's `pointers`, at both doors, as one body.

    `limits.card_payload_tokens` counted this subject only against the close before this card.
    Now the same subject measures the same column whichever verb files it: `BUDGET` naming
    `subject`, `unit`, `cap` and `measured`, with the terminal's body and the door's body
    compared to **each other** because both calls reach one `require_tokens` in
    `attempts.service`. And nothing was half-written: the row is byte-identical to what the claim
    left, in every column the debrief writes.

    `measured` is the token count of the **JSON text the column would hold**, not of the caller's
    dict, so it is recomputed here the way the service computes it and compared to the resolved
    cap — never to a number written in this file.
    """

    actor, token = _agent(call, "debrcap", 2)
    key = _card(call, "a debrief whose pointer blob is too wide")
    _to_ready(call, key)
    attempt = _claim(token, key)
    before = _stored(attempt)
    assert _lease(call, actor).get("attempt") == attempt, "the claim left no lease to lose"

    wide = _over_cap()
    cap, blob = _cap(), json.dumps(wide, ensure_ascii=False)
    measured = count_tokens(blob)
    assert measured > cap, f"the fixture stopped being over the cap it reads: {measured} <= {cap}"

    at_door = _refusal_shape(
        _door_error(
            token,
            "post_debrief",
            {
                "attempt_id": attempt,
                "failure_class": "env",
                "summary": _SUMMARY,
                "pointers": wide,
            },
        )
    )
    code, body, err = _debrief_at_terminal(call, attempt, pointers=blob)
    assert code != 0, f"the terminal stored an over-cap debrief `pointers`: {body}"
    assert body == {}, f"a refused debrief printed a payload: {body}"
    at_terminal = _terminal_error(err)

    assert at_door["code"] == "BUDGET", f"an over-cap blob was answered without a name: {at_door}"
    assert at_door == at_terminal, (
        f"the two doors answered one over-cap debrief `pointers` differently:\n"
        f"{at_door}\n{at_terminal}"
    )
    assert at_terminal["details"] == {
        "subject": "attempt.pointers",
        "unit": "tokens",
        "cap": cap,
        "measured": measured,
    }, f"the refusal did not carry the four names a caller can act on: {at_terminal}"
    assert "attempt.pointers" in at_terminal["message"], at_terminal
    assert "legal" not in at_terminal, f"a cap refusal named legal moves: {at_terminal}"
    assert _stored(attempt) == before, (
        f"a refused debrief stored part of what it measured:\nbefore={before}\n"
        f"after={_stored(attempt)}"
    )
    assert _history(call, key)[0]["status"] == "leased", "a cap refusal closed the attempt"


def test_the_same_value_answers_one_body_at_the_close_and_at_the_debrief(played, call) -> None:
    """The guard is **one** function, pinned as identity rather than as two presences.

    The ruling for this card was "extract the guard, do not copy it". Two copies of a rule agree
    right now and drift later, and the only surface where drift shows is the body a caller reads:
    same subject name, same unit, same measured, same message. So the same value — an over-cap
    object, then a list — is handed to `attempts.service.complete` and to
    `attempts.service.post_debrief` for one attempt, and the two rendered bodies are asserted
    **equal in full**, message included, for each of the two asks.

    The names themselves are pinned beside the equality: `subject == "attempt.pointers"` is what
    proves no second name was invented for one column, and the `column`/`found` pair is the one
    the close already answered with.
    """

    _actor, token = _agent(call, "debridn", 2)
    key = _card(call, "one attempt asked the same question by both write paths")
    _to_ready(call, key)
    attempt = _claim(token, key)

    wide = _over_cap()
    closed_wide = _service_refusal("complete", attempt, wide)
    debriefed_wide = _service_refusal("debrief", attempt, wide)
    assert closed_wide["code"] == debriefed_wide["code"] == "BUDGET", (
        f"the width ask was not named by both paths: {closed_wide} {debriefed_wide}"
    )
    assert closed_wide == debriefed_wide, (
        f"one over-cap `pointers` answered two different bodies:\n"
        f"complete={closed_wide}\npost_debrief={debriefed_wide}"
    )
    assert closed_wide["details"]["subject"] == "attempt.pointers", (
        f"a second subject name was invented for one column: {closed_wide}"
    )

    wrong = ["not", "an", "object"]
    closed_kind = _service_refusal("complete", attempt, wrong)
    debriefed_kind = _service_refusal("debrief", attempt, wrong)
    assert closed_kind["code"] == debriefed_kind["code"] == MALFORMED_ARGUMENT, (
        f"the outer-kind ask was not named by both paths: {closed_kind} {debriefed_kind}"
    )
    assert closed_kind == debriefed_kind, (
        f"one non-object `pointers` answered two different bodies:\n"
        f"complete={closed_kind}\npost_debrief={debriefed_kind}"
    )
    assert closed_kind["details"] == {"column": "pointers", "found": "an array"}, closed_kind
    assert _stored(attempt)["pointers"] == "{}", (
        "one of the four refused asks wrote the column it was refusing"
    )


def test_the_guard_names_every_outer_kind_it_can_meet(played, call) -> None:
    """The `found` half of the body is one vocabulary, not a per-verb guess.

    `cards.columns.kind_word` is what the read guard already used to say what a column holds; the
    same words answer here, at the debrief write path, for an array, a string, a number and a
    boolean. The `column` half always names `pointers`, because the guard is asked about a column
    and not about a verb.

    A JSON `null` is deliberately **not** in this list, and that is not an omission: at both doors
    a `null` is refused before the service is reached (the terminal's parser and the door's
    argument model, pinned in the two transport tests), and the service itself treats an absent
    pointer set as absent rather than as a wrong shape — which is what lets the terminal's
    omitted `--pointers-json` land on docs/03's `{}` default (pinned two tests below). A refusal
    here names a shape the caller can correct; an absent set needs no correction.
    """

    _actor, token = _agent(call, "debrkind", 2)
    key = _card(call, "a debrief asked about the shape of its pointers")
    _to_ready(call, key)
    attempt = _claim(token, key)
    before = _stored(attempt)

    for reported, found in (
        ([1, 2], "an array"),
        ("a transcript", "a string"),
        (7, "a number"),
        (True, "a boolean"),
    ):
        body = _refusal_shape(_service_refusal("debrief", attempt, reported))
        assert body["code"] == MALFORMED_ARGUMENT, f"a wrong kind was not named: {body}"
        assert body["details"] == {"column": "pointers", "found": found}, (
            f"the guard did not name the column and the kind it found for {reported!r}: {body}"
        )
        assert "legal" not in body, f"a guard on an argument named legal moves: {body}"

    assert _stored(attempt) == before, "a wrong-kinded ask stored something anyway"
    assert _history(call, key)[0]["status"] == "leased", "a wrong-kinded ask closed the attempt"


def test_a_refused_env_debrief_writes_none_of_the_routing_at_both_doors(played, call) -> None:
    """Placement, which is the whole card: a refused report survives as nothing.

    docs/06's `post_debrief` row already said a refused escalation leaves nothing behind (KBN-59,
    for a refusal the infra-fix lookup raised). This card reuses that sentence for a new reason:
    the **report itself** is refused, and the guard runs above the whole routing. `env` is the
    strongest class to pin, because it is the one the server routes with the most side effects —
    the move to `ready`, an `infra-fix` card created or reused, a `blocked_by` link, and the
    budget bump that can raise `min_level`.

    So, over one attempt and one board, both doors are refused, and every one of those effects is
    checked absent: the attempt row byte-identical and still `leased`, the lease still live, the
    feed unchanged (no `attempt.debriefed`), the card still `in_progress`, no new card in the
    project's listing, no link on the reported card, and `min_level` where it was with the
    derived failure count still zero.
    """

    actor, token = _agent(call, "debrplace", 2)
    key = _card(call, "the card whose env failure is refused at both doors")
    _to_ready(call, key)
    attempt = _claim(token, key)
    before, feed, keys = _stored(attempt), _feed(call), _listing(call)
    level, budget = _field(call, key, "min_level"), _budget()
    assert _field(call, key, "stage") == "in_progress", "the claim did not open the card"

    wide = _over_cap()
    at_door = _refusal_shape(
        _door_error(
            token,
            "post_debrief",
            {
                "attempt_id": attempt,
                "failure_class": "env",
                "summary": _SUMMARY,
                "pointers": wide,
            },
        )
    )
    code, body, err = _debrief_at_terminal(
        call, attempt, pointers=json.dumps(wide, ensure_ascii=False)
    )
    assert code != 0, f"the terminal accepted an over-cap env debrief: {body}"
    assert body == {}, f"a refused env debrief printed a payload: {body}"
    at_terminal = _terminal_error(err)
    assert at_door == at_terminal, (
        f"the two doors answered one refused env escalation differently:\n"
        f"{at_door}\n{at_terminal}"
    )

    assert _stored(attempt) == before, (
        f"the refused escalation wrote the attempt row: {_stored(attempt)}"
    )
    assert _history(call, key)[0]["status"] == "leased", "the refused escalation closed it"
    assert _lease(call, actor).get("attempt") == attempt, (
        f"the refused escalation released the lease: {_lease(call, actor)}"
    )
    assert _feed(call) == feed, "a refused env debrief published part of its routing"
    assert _field(call, key, "stage") == "in_progress", "a refused env debrief moved the card"
    assert _listing(call) == keys, "a refused env debrief wrote an infra-fix card"
    assert _links(token, key) == [], "a refused env debrief linked the card blocked_by"
    assert _field(call, key, "min_level") == level, "a refused env debrief raised min_level"
    assert _failures(key, 2) == 0, (
        f"a refused debrief counted against the level budget: {_failures(key, 2)} of {budget}"
    )


def test_the_same_attempt_files_again_and_the_env_routing_lands(played, call) -> None:
    """The other half of placement: the retry is a retry, not a loss.

    A refused report whose attempt is still leased is only useful if the **same `attempt_id`**
    can file again. So the attempt this board refused at both doors now files, at the door, with a
    `pointers` that fits, and this is when every effect the refusal withheld happens: the attempt
    closes as `failed/failure/env`, `attempt.debriefed` reaches the feed, the card moves to
    `ready`, one `infra-fix` card exists with the settings' own title and the label the reuse
    question asks for, the reported card carries the `blocked_by` link **in docs/02's direction**
    — the row runs **from** the reported card **to** the card the routing raised ("the original
    card gets `blocked_by` it"), which is the direction `unlink_card` and the `ILLEGAL_MOVE`
    blocker listing both read it in — and the lease is gone. The
    column then holds the very bytes the refusal had withheld — which is also the proof that a
    refusal withheld rather than truncated.

    The level did not move for one failure under `escalation.attempt_budget_per_level`, and the
    derived count is exactly 1: the refusals that came before it are not in that number.
    """

    actor, token = _agent(call, "debrland", 2)
    key = _card(call, "the card whose refused env escalation is filed again")
    _to_ready(call, key)
    attempt = _claim(token, key)
    keys, level = _listing(call), _field(call, key, "min_level")

    wide = _over_cap()
    refused = _refusal_shape(
        _door_error(
            token,
            "post_debrief",
            {
                "attempt_id": attempt,
                "failure_class": "env",
                "summary": _SUMMARY,
                "pointers": wide,
            },
        )
    )
    assert refused["code"] == "BUDGET", refused
    code, _body, err = _debrief_at_terminal(
        call, attempt, pointers=json.dumps(wide, ensure_ascii=False)
    )
    assert code != 0, f"the terminal took an over-cap env debrief: {err}"

    landed = _door_debrief(token, attempt, pointers=_POINTERS)
    assert landed["attempt"] == attempt, f"a refused attempt id no longer files: {landed}"
    assert (landed["status"], landed["outcome"], landed["failure_class"]) == (
        "failed",
        "failure",
        "env",
    ), landed

    rows = _history(call, key)
    assert [row["attempt"] for row in rows] == [attempt], rows
    assert (rows[0]["status"], rows[0]["outcome"], rows[0]["failure_class"]) == (
        "failed",
        "failure",
        "env",
    ), rows[0]
    assert _stored(attempt)["pointers"] == json.dumps(_POINTERS, ensure_ascii=False), (
        "the retry did not store the bytes the refusal had withheld"
    )
    assert _lease(call, actor) == {"lease": None}, f"the landed debrief kept the lease: {rows}"
    assert _field(call, key, "stage") == "ready", "the routing did not move the card"

    assert any(
        str(row.get("type")) == "attempt.debriefed" and str(row.get("attempt_id")) == attempt
        for row in _feed(call)
    ), f"the landed debrief published no `attempt.debriefed` for {attempt}"

    comers = [k for k in _listing(call) if k not in keys]
    assert len(comers) == 1, f"the routing wrote other than one new card: {comers}"
    raised = _call(token, "get_card_raw", {"card_key": comers[0]})
    assert str(raised["title_en"]) == _infra_title(), (
        f"the escalation card does not carry the settings' own title: {raised}"
    )
    assert list(raised["labels"]) == ["infra-fix"], f"the escalation card lacks its label: {raised}"
    assert str(raised["stage"]) == "ready", f"the escalation card is not `ready`: {raised}"
    infra_id = str(raised["id"])
    reported_id = str(_call(token, "get_card_raw", {"card_key": key})["id"])
    assert {"type": "blocked_by", "from": reported_id, "to": infra_id} in [
        {"type": str(row["type"]), "from": str(row["from_card"]), "to": str(row["to_card"])}
        for row in _links(token, key)
    ], (
        f"the reported card is not `blocked_by` the infra-fix card it just raised: "
        f"{_links(token, key)}"
    )
    assert _field(call, key, "min_level") == level, (
        "one failure under the resolved budget raised the level"
    )
    assert _failures(key, 2) == 1, f"the refusals were counted after all: {_failures(key, 2)}"


def test_a_control_walk_lands_two_failures_and_the_budget_raises_the_level(
    played, call
) -> None:
    """Why the unchanged-level pins above are evidence and not an accident.

    A level that never moves anywhere makes "a refused debrief did not raise it" unfalsifiable. So
    one card is debriefed twice at `other` — the class docs/02 routes to `ready` with no
    `infra-fix` card and no `blocked_by` link, which is what keeps the second claim legal — and
    once the derived count reaches `escalation.attempt_budget_per_level`, read from settings
    rather than typed, `min_level` moves up by exactly one and the budget window opens again
    (docs/02: the count starts at the last `card.escalated`, which is why the count this query
    answers falls back to zero the moment the bump lands).

    Every debrief in this test files a fitting `pointers`; the refusal pins live elsewhere. This
    test exists to show the bump this board derives is real, so that the refusals which did not
    cause it are a finding rather than a coincidence.
    """

    actor, token = _agent(call, "debrbudget", 2)
    key = _card(call, "a card whose two real failures exhaust one level budget")
    _to_ready(call, key)
    budget = _budget()
    assert budget >= 2, f"the resolved budget ({budget}) cannot carry this walk"
    start = _field(call, key, "min_level")
    assert _failures(key, 2) == 0, "the walk did not start from an empty budget"

    first = _claim(token, key)
    _door_debrief(token, first, failure_class="other", pointers=_POINTERS)
    assert _failures(key, 2) == 1, f"the first real failure was not counted: {_failures(key, 2)}"
    assert _field(call, key, "min_level") == start, (
        f"one failure under a budget of {budget} raised the level"
    )
    assert _field(call, key, "stage") == "ready", "the `other` routing moved the card wrongly"

    second = _claim(token, key)
    assert _failures(key, 2) == 1, "a card back in `ready` lost the failure it already owed"
    _terminal_debrief_landed(call, second, failure_class="other")
    assert _field(call, key, "min_level") == start + 1, (
        f"the budget was reached and nothing moved: level={start} failures={budget}"
    )
    assert _failures(key, 2) == 0, (
        f"the escalation did not reopen the budget window: {_failures(key, 2)} counted"
    )
    assert _field(call, key, "stage") == "ready", "the routing moved the card oddly"
    assert _lease(call, actor) == {"lease": None}, "the walk left a lease behind"


def test_a_non_object_at_the_terminal_is_argparse_usage_and_not_a_code(
    board, played, call
) -> None:
    """What the **terminal** really answers for a wrong outer kind, pinned as it is.

    `attempt debrief --pointers-json` is typed by `cli._json_object`, which parses the text and
    then refuses anything that is not a dict, so no non-object reaches the service through this
    door. The answer is usage text on stderr and exit 2 — **not** `MALFORMED_ARGUMENT`, and no
    refusal body at all — because the service never saw the ask. A test written against the code
    the guard holds would fail here; the honest answer is the asymmetry, and the parser names the
    kind it wanted.

    Nothing is stored, the attempt stays leased and the card stays open, which is the half both
    doors share. A JSON `null` is in this list because the parser is what refuses it here: the
    service never sees a `null` through a door at all.
    """

    _actor, token = _agent(call, "debrterm", 2)
    key = _card(call, "a card whose terminal debrief is asked a non-object")
    _to_ready(call, key)
    attempt = _claim(token, key)
    before, feed = _stored(attempt), _feed(call)

    for payload in ('["not","an","object"]', '"a transcript"', "7", "true", "null"):
        code, out, err = _grammar_ask(
            board,
            [
                "attempt",
                "debrief",
                attempt,
                "--class",
                "env",
                "--summary",
                _SUMMARY,
                "--pointers-json",
                payload,
            ],
        )
        assert code == 2, f"the parser answered a non-object with exit {code}: {err}"
        assert not out.strip(), f"a refused parser ask printed a payload: {out}"
        assert "usage:" in err and "attempt debrief" in err, (
            f"the parser answered with something other than usage text: {err}"
        )
        assert "must be a JSON object" in err, f"the parser did not name the kind: {err}"

    assert _stored(attempt) == before, "a wrong-kinded ask stored something anyway"
    assert _feed(call) == feed, "the parser's refusal published anything"
    assert _history(call, key)[0]["status"] == "leased"
    assert _field(call, key, "stage") == "in_progress", (
        "the parser's refusal moved the card the debrief would have moved"
    )


def test_the_door_answers_a_bad_or_missing_pointer_with_no_body_at_all(played, call) -> None:
    """What the **door** really answers, for a wrong kind and for no argument at all.

    MCP SDK 2.3.0 validates tool arguments against the model it builds from the handler
    signature, so a `pointers` arriving as a list never reaches the tool body: the call comes back
    `is_error` with **no structured content** and the SDK's own prose. The same shape of answer
    covers the argument being **absent** — docs/06 declares `pointers` here without a `?`, so this
    door requires it, and the SDK says so in its own words with no code of the board's.

    Both cases prove the same thing about this card's guard: no partial validation ran, so the
    attempt is untouched and the routing never started. That is also the recorded half of the
    divergence this card does not reconcile — the terminal's flag is optional and the door's
    argument is required — and the next test pins where the terminal's omission lands.
    """

    _actor, token = _agent(call, "debrdoor", 2)
    key = _card(call, "a card whose door debrief is asked a non-object and then nothing")
    _to_ready(call, key)
    attempt = _claim(token, key)
    before, feed = _stored(attempt), _feed(call)

    for wrong in (["not", "an", "object"], "a transcript", 7, True):
        is_error, content, text = _debrief_at_door(token, attempt, pointers=wrong)
        assert is_error, f"the door took a wrong-kinded `pointers`: {content}"
        assert content is None, f"the SDK's argument answer carried a structured body: {content}"
        assert "dict_type" in text and "valid dictionary" in text, (
            f"the door answered a non-object with other than the SDK's own text: {text}"
        )
        assert "pointers" in text, f"the SDK's answer did not name the argument: {text}"
        assert "BUDGET" not in text and MALFORMED_ARGUMENT not in text, (
            f"a code the service never reached appeared at the door: {text}"
        )

    for sent in (None, ["still", "not", "a", "dict"]):
        is_error, content, text = _debrief_at_door(token, attempt, pointers=sent)
        assert is_error, f"the door accepted `pointers={sent!r}`: {content}"
        assert content is None, f"a wrong-argument answer carried a structured body: {content}"
        assert "pointers" in text, f"the SDK's answer did not name the argument: {text}"

    is_error, content, text = _debrief_at_door(token, attempt, omit=True)
    assert is_error, f"the door accepted a debrief with no `pointers` at all: {content}"
    assert content is None, f"a missing-argument answer carried a structured body: {content}"
    assert "pointers" in text, f"the SDK's answer did not name the missing argument: {text}"
    assert MALFORMED_ARGUMENT not in text and "BUDGET" not in text, (
        f"the door answered a missing argument with a board code: {text}"
    )

    assert _stored(attempt) == before, "a refused door ask stored something anyway"
    assert _feed(call) == feed, "a refused door ask published the routing it never reached"
    assert _history(call, key)[0]["status"] == "leased"
    assert _field(call, key, "stage") == "in_progress", "a refused door ask moved the card"


def test_the_terminal_may_omit_pointers_and_the_column_keeps_its_default(played, call) -> None:
    """The divergence, recorded rather than reconciled: the terminal's flag is optional.

    `attempt debrief` without `--pointers-json` is accepted — the attempt closes, the card is
    routed — and the `pointers` column stays at docs/03's `{}`, which both doors then read back as
    `{}` and the payload line renders with no transcript tail. The MCP door refuses the same
    omission (the previous test), so this one argument is required at one door and optional at the
    other.

    That asymmetry is stated here so a reader can see it, and left where docs/06 now leaves it:
    with the KBN-54 family of door/terminal parity, not with a width card. Reconciling it would
    change a door's grammar, and this card's ruling is that the **column** gets guarded, not that
    the two doors get aligned.
    """

    actor, token = _agent(call, "debrnone", 2)
    key = _card(call, "a terminal debrief that named no pointers")
    _to_ready(call, key)
    attempt = _claim(token, key)

    code, body, err = _debrief_at_terminal(call, attempt, failure_class="env")
    assert code == 0, f"the terminal refused an omitted `--pointers-json`: {err}"
    assert (body["status"], body["outcome"], body["failure_class"]) == (
        "failed",
        "failure",
        "env",
    ), body
    assert _stored(attempt)["pointers"] == "{}", (
        "the omitted argument wrote something other than the column's declared default"
    )
    assert _field(call, key, "stage") == "ready", "the omission changed the routing"
    assert _lease(call, actor) == {"lease": None}, "the omitted argument kept the lease"

    row, entry = _history(call, key)[0], _door_history(token, key)[0]
    assert row["pointers"] == {} and entry["pointers"] == {}, (
        f"the read did not answer the declared default at both doors: cli={row['pointers']} "
        f"mcp={entry['pointers']}"
    )
    assert entry["summary"] == _SUMMARY, f"the door lost the summary it alone answers: {entry}"
    rendered = _call(token, "get_card", {"card_key": key})["payload"]
    assert "PREVIOUS ATTEMPTS" in rendered, rendered
    assert "transcript:" not in rendered, (
        f"a debrief with no pointers rendered a pointer:\n{rendered}"
    )


def test_a_landed_debrief_pointer_still_renders_in_a_card_payload(played, call) -> None:
    """The green direction: the guard measures, it does not re-shape the render.

    docs/06-conventions still records that `cards.service._debrief_line` parses
    `attempts.pointers` **bare**, beside neither guard, and this card adds no read guard in front
    of a payload line. What it owes instead is the proof that a debrief which passes the two asks
    still reaches that line: the transcript the attempt filed appears under `PREVIOUS ATTEMPTS`,
    at the terminal's `--payload` and at the door's `get_card`, from one renderer whose bodies can
    be compared byte for byte, and both doors read the column back in stored key order.

    The stored text is also compared against the **close's** write of the same value: one column,
    one storage form, whichever verb filed it.
    """

    _actor, token = _agent(call, "debrgreen", 2)
    debriefed = _card(call, "a card whose debrief filed pointers")
    closed = _card(call, "a card whose close filed the same pointers")
    for key in (debriefed, closed):
        _to_ready(call, key)

    first = _claim(token, debriefed)
    _door_debrief(token, first, failure_class="test_fail", pointers=_POINTERS)
    second = _claim(token, closed)
    done = _call(
        token,
        "complete_attempt",
        {
            "attempt_id": second,
            "outcome": "success",
            "verification_results": _HONEST,
            "pointers": _POINTERS,
        },
    )
    assert str(done["status"]) == "completed", f"the close did not close the attempt: {done}"

    stored = json.dumps(_POINTERS, ensure_ascii=False)
    assert _stored(first)["pointers"] == stored, "the debrief stored the column differently"
    assert _stored(second)["pointers"] == stored, (
        "the two write paths of one column left two forms: "
        f"debrief={_stored(first)['pointers']} close={_stored(second)['pointers']}"
    )

    row, entry = _history(call, debriefed)[0], _door_history(token, debriefed)[0]
    assert row["pointers"] == _POINTERS, f"the terminal did not copy `pointers` back: {row}"
    assert entry["pointers"] == _POINTERS, f"the door did not copy `pointers` back: {entry}"
    assert list(entry["pointers"]) == list(_POINTERS), (
        f"a stored `pointers` came back re-ordered: {list(entry['pointers'])}"
    )

    rendered = _call(token, "get_card", {"card_key": debriefed})["payload"]
    code, body, err = call(["card", "show", debriefed, "--payload"])
    assert code == 0, f"the terminal refused a payload it should answer: {err}"
    assert str(body["payload"]) == rendered, (
        f"the two doors rendered one card's payload differently:\n"
        f"terminal={body['payload']}\ndoor={rendered}"
    )
    assert "PREVIOUS ATTEMPTS" in rendered, rendered
    assert "failure/test_fail" in rendered, rendered
    assert f"(transcript: {_POINTERS['transcript']})" in rendered, (
        f"the pointers a debrief filed never reached the render line:\n{rendered}"
    )


def test_the_summary_cap_is_untouched_and_still_speaks_first(played, call) -> None:
    """The cap this card does **not** touch, pinned so the change is provably narrow.

    `attempt.summary` against `limits.debrief_summary_tokens` is an existing rule and is
    unchanged. It is also the ask that runs **first**, so a debrief over both caps answers the
    summary — a reader who wondered whether the new ask had been slipped above the old one can
    read the order off the subject name. And a debrief over the summary alone still refuses with
    the summary's own resolved cap, so nothing about that subject moved when the pointer asks
    joined the call.
    """

    _actor, token = _agent(call, "debrsumm", 2)
    key = _card(call, "a debrief whose summary is over its own cap")
    _to_ready(call, key)
    attempt = _claim(token, key)
    before = _stored(attempt)

    wide_summary = _over_summary()
    summary_cap, measured = _summary_cap(), count_tokens(wide_summary)
    assert measured > summary_cap, (
        f"the summary fixture stopped being over its cap: {measured} <= {summary_cap}"
    )
    code, body, err = _debrief_at_terminal(call, attempt, summary=wide_summary, pointers="{}")
    assert code != 0, f"the terminal stored an over-cap summary: {body}"
    only_summary = _terminal_error(err)
    assert only_summary["code"] == "BUDGET", only_summary
    assert only_summary["details"] == {
        "subject": "attempt.summary",
        "unit": "tokens",
        "cap": summary_cap,
        "measured": measured,
    }, f"the summary refusal moved or changed its names: {only_summary}"

    at_door = _refusal_shape(
        _door_error(
            token,
            "post_debrief",
            {
                "attempt_id": attempt,
                "failure_class": "env",
                "summary": wide_summary,
                "pointers": _over_cap(),
            },
        )
    )
    assert at_door["code"] == "BUDGET", at_door
    assert at_door["details"]["subject"] == "attempt.summary", (
        f"the new pointer ask answered before the summary ask: {at_door}"
    )
    assert _stored(attempt) == before, "an over-cap summary stored its debrief anyway"


def test_no_new_setting_key_joined_and_the_debrief_cap_is_the_resolved_number(
    played, call, monkeypatch
) -> None:
    """No magic number, and no new key: the debrief reads the cap the board sets.

    docs/09's row for `limits.card_payload_tokens` now counts this subject against the **existing**
    setting — one cap, five subjects, count unchanged — so:

    * `Limits` gained no field for a debrief blob, and the models stay `extra="forbid"`, so a key
      nobody declared fails loudly at the door that reads settings instead of being ignored
      (CLAUDE.md's closed-models rule);
    * the number a debrief refusal prints is the **resolved** one, moved through docs/09's chain to
      one token under this payload's own measure. The same bytes are then refused, and one token
      higher they are stored: the payload never changed, only the bound did, which is what a
      service holding a literal could not do.

    The refusal arrives as a **body** here, with the call not flagged as failed — which is how
    this door carries a service refusal at all (docs/06: the transport carries the code), and the
    contrast with the two transport pins above is that the SDK's argument answers arrive the other
    way round: failed call, no body.
    """

    default = _cap()
    named = set(Limits.model_fields)
    assert not [key for key in named if "pointer" in key or "usage" in key], (
        f"a new setting key joined instead of a new subject: {sorted(named)}"
    )
    assert {"card_payload_tokens", "debrief_summary_tokens"} <= named, sorted(named)
    with pytest.raises(ValidationError):
        Limits.model_validate({"debrief_pointers_tokens": default})

    _actor, token = _agent(call, "debrres", 2)
    key = _card(call, "a debrief whose cap comes from the resolved settings")
    _to_ready(call, key)
    attempt = _claim(token, key)

    payload = {
        "transcript": "y" * (default * 2 + 40),
        "branch": "kaban/KBN-65-debrief-pointer-cap",
    }
    blob = json.dumps(payload, ensure_ascii=False)
    measured = count_tokens(blob)
    assert measured < default, (
        f"the fixture is not under the cap it reads: {measured} >= {default}"
    )

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(measured - 1))
    assert _cap() == measured - 1, f"the resolved cap did not move with the setting: {_cap()}"
    is_error, content, _text = _debrief_at_door(token, attempt, pointers=payload)
    assert content and "error" in content, f"the debrief used a cap of its own: {content}"
    assert not is_error, (
        f"a board refusal at this door is a body, not a failed tool call: {_text}"
    )
    refused = _refusal_shape(dict(content["error"]))
    assert refused["details"] == {
        "subject": "attempt.pointers",
        "unit": "tokens",
        "cap": measured - 1,
        "measured": measured,
    }, f"the refusal printed a cap this board never set: {refused}"
    assert _stored(attempt)["pointers"] == "{}", "the refused ask stored its payload anyway"

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(measured))
    landed = _door_debrief(token, attempt, pointers=payload)
    assert str(landed["status"]) == "failed", f"the same bytes at one token higher: {landed}"
    assert _stored(attempt)["pointers"] == blob, "the accepted debrief did not store these bytes"
