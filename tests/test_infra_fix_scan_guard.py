"""KBN-59: the infra-fix lookup the `env` routing runs is a scan, and its refusal erases nothing.

`attempts.service._open_infra_fix` asks docs/02's `env` question — does this project
already hold an open card labeled `infra-fix`, to reuse instead of writing a pile of
identical cards? It asked it with a bare `json.loads(row.labels)` once per row of
`list_stage`, which is a **scan** in the sense docs/06 06-conventions settled on
2026-11-01 (KBN-50), and it sat outside the set of asks that answer
`MALFORMED_COLUMN`. So one card of the project holding text that will not parse
raised `JSONDecodeError` — and where that read is reached is what made it expensive
rather than cosmetic: the lookup runs only from the `env` branch of `post_debrief`,
**after** the attempt closed, `attempt.debriefed` was published and the card moved,
all in one transaction. The rollback took the report with it. The call an agent makes
when it is stuck erased that it was stuck: no attempt close, no debrief row, no
routing, lease still live, and nothing on the record saying why the card stopped.

docs/06 was amended first (legitimacy 3, authorized by the board owner when this card
was filed): the `post_debrief` row now states that an env escalation can be refused,
what survives it (**nothing**), what stays (the attempt `leased`, the lease live, so
the same `attempt_id` and summary are retryable) and who fixes what; the
06-conventions reach sentence joins the lookup as a third **scan**, on the model of
the KBN-50 and KBN-58 widenings in the same sentence. The fix is the guard KBN-50
landed: `cards.columns.ScanColumns`, whose `parse` records damage and returns `None`
and whose `refuse` answers once for every damaged row it read.

What this file pins:

* **the refusal is named, and names every row the lookup reached** —
  `MALFORMED_COLUMN` with the scan's `details` shape (`malformed` sorted
  `{card, column}` pairs, `count` their number), no traceback and no bodyless call at
  either door, both doors compared to **each other**;
* **it propagates, so nothing of the debrief lands** — no attempt close (the history
  row is still `leased`), no lease cleared, no `attempt.debriefed` row in the feed, no
  stage move (still `in_progress`), no `infra-fix` card and no `blocked_by` link, all
  read back through the board's own verbs (`attempt history`, `attempt current`,
  `events show`, `card show`, `card list`, `get_card_raw`) and never through sqlite;
* **the same report lands once the column is re-typed** — the identical
  `post_debrief` on the same `attempt_id` now closes the attempt as `failure/env`,
  publishes `attempt.debriefed`, moves the card to `ready`, creates the `infra-fix`
  card and links `blocked_by`, which is what makes the refusal a retry and not a loss;
* **the ruling on the one control-flow question** — the lookup keeps its early
  `return`: finding an open `infra-fix` card *is* the answer, so damage the read
  never reached (or reached on the way to an answer it did find) refuses nothing, and
  the refusal therefore names every damaged row the lookup reached, never "every card
  in the project". The full-scan alternative — read the whole project before deciding,
  so a damaged row behind the found card also refuses — is the reading **not built**;
  so is the two-transaction one, where the debrief lands even when the lookup cannot.

Damage is planted as stored bytes the way `tests/test_scan_column_shape.py` and
`tests/test_claim_column_consult.py` plant it — one named `sa.text` statement per
column, never composed — and it is always **unparseable** text: a well-formed value of
the wrong JSON kind is KBN-56's question. The repair is a stored write with that same
statement, because the retry has to prove the *lookup*; the door-side route `labels`
does have (`update_card` / `card update`) is pinned in
`tests/test_column_consult_guard.py` and is not this card's claim. Each test plants
its damage in a project that holds **no** open `infra-fix` card, so the lookup walks
the whole project and the refusal is order-independent.

Both doors run through one board: the CLI caller the `call` fixture binds, and an MCP
door of its own per call (the wiring `tests/test_list_column_shape.py` set). Every
test is synchronous: the CLI verbs run their own event loop, so door calls are wrapped,
not awaited.
"""

import asyncio
import json
from typing import Any

import httpx2
import sqlalchemy as sa
from kabanai.core.config import ProjectSettings, resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.mcp import Door
from kabanai.modules.projects.service import find_project, resolve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: One statement per column, named by column, exactly as the earlier damage files
#: write it: the guard is proven against the store, not against a mocked row. Keyed
#: by the card's own `key` rather than its internal id, because this file has to
#: re-type a column it has already damaged, and the damaged card can no longer hand
#: back its id through any verb of this board (docs/06 `get_card_raw`, KBN-46).
_DAMAGE = sa.text(
    "update cards set labels = :value where id = (select id from cards where key = :card)"
)

#: Unparseable text, never a wrong-but-valid JSON kind (KBN-56 owns that): two bare
#: words with a comma are neither an array nor a string, which is the whole of the
#: damage a scan has to answer.
_BAD_LABELS = "translation, infra"

#: Well-formed text the repair writes back through the same statement. Deliberately
#: **not** the infra-fix label: the retry has to show the lookup finding no open
#: infra-fix card and writing one, not finding a re-typed row and reusing it.
_GOOD_LABELS = '["translation"]'

def _infra_title() -> str:
    """The title the routing gives the card it creates: `guidance.infra_fix_title`.

    The project's own resolved settings (docs/09's deep-merge), not a copy of the
    default — so a test that follows a setting an operator moved stays green, and one
    that leaned on a literal would not.
    """

    async def read() -> ProjectSettings:
        async with readonly() as conn:
            return await resolve(conn, (await find_project(conn, "kaban")).id)

    return str(asyncio.run(read()).guidance.infra_fix_title)

_SUMMARY = "the runner has no network, so every gate dies before it runs"


async def _wire(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None]:
    """One tool call over the wire, through a door of its own.

    Both halves of the answer come back untouched, because the crash this card fixes
    reaches the client as a call with **no body at all** (`structured_content` null,
    `is_error` true) — and a helper that asserted structured content before the test
    could look would hide the difference between a refusal and a bodyless crash.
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

    Parsing is the assertion: on `main` the same ask ends as a bodyless call, because
    a `JSONDecodeError` out of the lookup reaches the SDK as `is_error` with nothing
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


def _write(key: str, text: str) -> None:
    """One stored write into one card's `labels`, past every verb of this board.

    Keyed by the card's `key`, the identity the board itself speaks. The repair is
    deliberately a **stored** write rather than `update_card`: this file's question is
    the lookup, so the retry has to prove that a column which parses answers the scan,
    not that an edit verb reaches one (`labels` is editable through `update_card` /
    `card update` for a caller whose level may edit it, and that route is pinned in
    `tests/test_column_consult_guard.py`, not here). It also has to be a statement
    this file can run after the damage is stored, and by then no read of that row
    answers: the exact view refuses it (docs/06 `get_card_raw`, KBN-46), so the id is
    not available to key a write with.
    """

    async def run() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE, {"value": text, "card": key})

    asyncio.run(run())


def _poison(key: str) -> None:
    """Store unparseable `labels` text on one card."""

    _write(key, _BAD_LABELS)


def _retype(key: str) -> None:
    """Re-type the same column with well-formed text — the repair, at the store."""

    _write(key, _GOOD_LABELS)


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str, *, label: str | None = None) -> str:
    """One more card, created the way a human creates one: the terminal."""

    argv = ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    if label is not None:
        argv += ["--label", label]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before an agent can claim it (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _claim(call, key: str, actor: str) -> str:
    """An agent's own live attempt on a card: the id every later ask names."""

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim: {err}"
    return str(body["attempt"])


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _history(call, key: str) -> list:
    """Every attempt row this board can name for one card (`attempt history`)."""

    code, rows, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the board refused its own history: {err}"
    return list(rows)


def _lease(call, actor: str) -> Any:
    """The actor's live lease, or `{"lease": None}` (`attempt current`)."""

    code, body, err = call(["attempt", "current", "--project", "kaban", "--actor", actor])
    assert code == 0, f"the board refused its own lease read: {err}"
    return body


def _stage(call, key: str) -> str:
    """The stage of a card, read off the compact `card show` projection."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the compact projection refused a card it can read: {err}"
    return str(body["stage"])


def _listing(call) -> list[str]:
    """Every key this project's unfiltered listing answers, **sorted**.

    The compact row parses no JSON column (docs/06 `list_cards`, KBN-50), so this read
    still answers over a project whose rows hold damaged `labels` — which is exactly
    what makes it the read that can ask "did an infra-fix card appear?" while the
    label-filtered sibling cannot. Sorted, because the listing's own order follows the
    queue's stage and act order (docs/06 `list_cards`) and a landed debrief moves a
    card: which keys exist is this card's question, in what order they answer is not.
    """

    code, rows, err = call(["card", "list", "--project", "kaban", "--limit", "50"])
    assert code == 0, f"the unfiltered listing refused over a column it never reads: {err}"
    assert isinstance(rows, list), f"`card list` printed {rows!r}, not a row array"
    return sorted(str(row["key"]) for row in rows)


def _links(token: str, key: str) -> list[dict]:
    """One card's link rows, through the exact view docs/06 types them in."""

    return [dict(row) for row in _call(token, "get_card_raw", {"card_key": key})["links"]]


def _damage_board(call) -> tuple[str, str, str]:
    """One claimable card, and two rows of the same project whose `labels` will not parse.

    The project holds no open `infra-fix` card, so the lookup walks the whole project
    and every damaged row it reaches is in the refusal whichever order the queue
    answers them in — which is what makes the damage tests order-independent. The
    claimed card's own columns stay readable: the reads that check what a refused
    debrief wrote go through it, and a damaged card cannot answer one. The two
    damaged rows sit in two different stages (one left in `backlog`, one moved to
    `ready`), so the refusal is not an artifact of where the queue happened to start.
    """

    subject = _card(call, "the card whose env failure is being reported")
    _to_ready(call, subject)
    first = _card(call, "a card whose labels the board cannot read")
    second = _card(call, "another card whose labels will not parse")
    _to_ready(call, second)
    _poison(first)
    _poison(second)
    return subject, first, second


def test_an_env_debrief_over_unreadable_labels_refuses_by_name_at_both_doors(
    played, call
) -> None:
    """Acceptance `B1` and `B2`: the scan refuses, and the refused debrief writes nothing.

    One agent's live attempt, and two cards of the project whose stored `labels` will
    not parse. The `env` routing has to read those labels to answer its reuse question,
    so the escalation answers `MALFORMED_COLUMN` with the scan's `details` — **both**
    damaged pairs in one refusal, sorted by card key then column — and the two doors
    answer that body to each other, byte for byte.

    Then the half that made this card worth filing: none of the debrief survives. The
    attempt is still `leased` and its lease still live, so the report is retryable; no
    `attempt.debriefed` row reached the feed; the card kept `in_progress`; no
    `infra-fix` card exists and the reported card carries no `blocked_by` link. Every
    one of those reads is a board verb — `attempt history`, `attempt current`,
    `events show`, `card show`, `card list`, `get_card_raw` — never the database.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "envbot", 2)
    subject, first, second = _damage_board(call)
    attempt = _claim(call, subject, "envbot")
    feed = _feed(call)
    history = _history(call, subject)
    lease = _lease(call, "envbot")
    keys = _listing(call)
    assert _stage(call, subject) == "in_progress", "the claim did not put the card in progress"
    assert [row["status"] for row in history] == ["leased"], history

    # The terminal: refused by name, with both pairs, and no payload.
    code, body, err = call(
        ["attempt", "debrief", attempt, "--class", "env", "--summary", _SUMMARY]
    )
    assert code != 0, f"the env escalation answered over an unreadable column: {body}"
    assert body == {}, f"a refused escalation answered a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the lookup answered the damage without a name: {at_terminal}"
    )
    assert at_terminal["details"] == {
        "malformed": [
            {"card": first, "column": "labels"},
            {"card": second, "column": "labels"},
        ],
        "count": 2,
    }, f"one refusal did not name both rows the scan read: {at_terminal}"

    # The same ask at the MCP door: one service call, so one body, compared to the
    # terminal rather than to a wording copied out of docs/06.
    at_door = _door_error(
        bot,
        "post_debrief",
        {"attempt_id": attempt, "failure_class": "env", "summary": _SUMMARY, "pointers": {}},
    )
    assert at_door == at_terminal, (
        f"the two doors answered one damaged scan differently:\n{at_door}\n{at_terminal}"
    )

    # The refused escalation wrote none of its effects.
    assert _history(call, subject) == history, "a refused debrief closed the attempt"
    assert [row["status"] for row in _history(call, subject)] == ["leased"], (
        "a refused debrief closed the attempt it should have left open"
    )
    assert _lease(call, "envbot") == lease, "a refused debrief dropped the live lease"
    assert _feed(call) == feed, "a refused debrief touched the feed"
    assert _stage(call, subject) == "in_progress", "a refused debrief moved the card"
    assert _listing(call) == keys, "a refused debrief wrote an infra-fix card"
    carried = _links(human, subject)
    assert carried == [], f"a refused debrief linked the reported card: {carried}"
    # And the damage is still the damage that was stored: the exact view of each
    # damaged card still answers the pair, so no partial write replaced it.
    for key in (first, second):
        raw = _door_error(human, "get_card_raw", {"card_key": key})
        assert raw["code"] == "MALFORMED_COLUMN", raw
        assert raw["details"] == {"card": key, "column": "labels"}, raw


def test_the_same_env_debrief_lands_once_the_column_is_retyped(played, call) -> None:
    """Acceptance `B3`, the retry half: the refusal is a retry, not a lost report.

    The same board, the same `attempt_id`, the same `failure_class` and `summary` — one
    repair in between, and that repair is a **stored write**, because this card's point
    is the lookup: the column is re-typed with the same statement that damaged it
    (`labels` is editable through `update_card` / `card update` too, and that route is
    pinned in `tests/test_column_consult_guard.py`, not here).

    Once the project's rows parse, the identical `post_debrief` lands with its whole
    routing: the attempt closes as `failure/env`, `attempt.debriefed` reaches the feed,
    the card moves to `ready`, the lease is gone, one `infra-fix` card exists with the
    title `guidance.infra_fix_title`, and the reported card carries a `blocked_by` link
    to it. Nothing here needed a new attempt, and nothing needed a repair verb this
    build does not have.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "debriefer", 2)
    subject, first, second = _damage_board(call)
    attempt = _claim(call, subject, "debriefer")
    feed = _feed(call)
    keys = _listing(call)

    refused = _door_error(
        bot,
        "post_debrief",
        {"attempt_id": attempt, "failure_class": "env", "summary": _SUMMARY, "pointers": {}},
    )
    assert refused["code"] == "MALFORMED_COLUMN", refused
    assert _history(call, subject)[0]["status"] == "leased", (
        f"the refused escalation closed the attempt it owed open: {_history(call, subject)}"
    )

    _retype(first)
    _retype(second)

    landed = _call(
        bot,
        "post_debrief",
        {"attempt_id": attempt, "failure_class": "env", "summary": _SUMMARY, "pointers": {}},
    )
    assert landed == {
        "attempt": attempt,
        "status": "failed",
        "outcome": "failure",
        "failure_class": "env",
    }, f"the retry did not land on the attempt it was refused on: {landed}"

    # The whole routing, read back through the board's verbs.
    closed = _history(call, subject)
    assert closed[0]["status"] == "failed" and closed[0]["outcome"] == "failure", closed
    assert closed[0]["failure_class"] == "env", closed
    left = _lease(call, "debriefer")
    assert left == {"lease": None}, f"the landed debrief left a lease: {left}"
    assert _stage(call, subject) == "ready", "the env routing did not move the reported card"
    rows = _feed(call)
    assert len(rows) > len(feed), "the landed debrief published nothing"
    debriefed = [row for row in rows if row["type"] == "attempt.debriefed"]
    assert [row["attempt_id"] for row in debriefed] == [attempt], debriefed
    # The payload is the registered shape of `attempt.debriefed` (events/types.py),
    # and `auto` is false because this debrief was filed by the agent, not by the
    # lease sweep.
    assert debriefed[0]["payload"] == {
        "failure_class": "env",
        "summary": _SUMMARY,
        "auto": False,
    }, debriefed

    # The escalation itself: one infra-fix card, the settings' own title, `ready`,
    # and the reported card blocked by it.
    after = _listing(call)
    new_comers = [key for key in after if key not in keys]
    assert len(new_comers) == 1, f"the env routing wrote {len(new_comers)} new cards: {new_comers}"
    infra = new_comers[0]
    raised = _call(human, "get_card_raw", {"card_key": infra})
    assert str(raised["stage"]) == "ready", f"the escalation card is not in `ready`: {raised}"
    # `title_en` is the column docs/03 declares, and `raw()` hands back the row's own
    # field names, so this is the name the exact view answers under.
    assert str(raised["title_en"]) == _infra_title(), (
        f"the escalation card does not carry the settings' own title: {raised}"
    )
    assert list(raised["labels"]) == ["infra-fix"], (
        f"the escalation card lacks the label the reuse question asks for: {raised}"
    )
    assert _stage(call, infra) == "ready", f"the escalation card is not `ready`: {infra}"
    links = _links(human, subject)
    infra_id = str(_call(human, "get_card_raw", {"card_key": infra})["id"])
    assert [{"type": row["type"], "to_card": row["to_card"]} for row in links] == [
        {"type": "blocked_by", "to_card": infra_id}
    ], f"the reported card is not blocked by the infra-fix card: {links}"


def test_an_open_infra_fix_card_ends_the_scan_before_any_refusal(played, call) -> None:
    """The ruling on the one control-flow question, pinned rather than assumed.

    The lookup's job is "is there an open infra-fix card?", so finding one is a
    complete answer and the early `return` stays: this board has an open `infra-fix`
    card **and** a card whose `labels` will not parse, and the env escalation lands,
    reusing the card it found and writing no second one. `details` name every damaged
    row **the lookup reached**, never "every card in the project" — and a lookup that
    answered the question it was asked is not the one that refuses.

    The full-scan reading (finish the whole project before deciding, so damage behind
    the found card refuses too) is the alternative this card recorded and did not
    build; so is the two-transaction one, where the debrief lands even when the lookup
    cannot.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "reusebot", 2)
    infra = _card(call, "the infra-fix card the routing reuses", label="infra-fix")
    _to_ready(call, infra)
    subject = _card(call, "another card whose env failure is being reported")
    _to_ready(call, subject)
    damaged = _card(call, "a card whose labels the board cannot read")
    _poison(damaged)
    attempt = _claim(call, subject, "reusebot")
    keys = _listing(call)

    landed = _call(
        bot,
        "post_debrief",
        {"attempt_id": attempt, "failure_class": "env", "summary": _SUMMARY, "pointers": {}},
    )
    assert landed == {
        "attempt": attempt,
        "status": "failed",
        "outcome": "failure",
        "failure_class": "env",
    }, f"the escalation did not land over a lookup that had already answered: {landed}"

    # The reuse, not a pile: the same infra-fix card, one new card in the project
    # (the reported card blocked by it is a link, not a row).
    assert _listing(call) == keys, "the routing wrote a second infra-fix card"
    links = _links(human, subject)
    infra_id = str(_call(human, "get_card_raw", {"card_key": infra})["id"])
    assert [{"type": row["type"], "to_card": row["to_card"]} for row in links] == [
        {"type": "blocked_by", "to_card": infra_id}
    ], f"the reported card is not blocked by the card the lookup reused: {links}"
    # The damaged row is still damaged and still unread, and it refused nothing.
    raw = _door_error(human, "get_card_raw", {"card_key": damaged})
    assert raw["details"] == {"card": damaged, "column": "labels"}, raw
