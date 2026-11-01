"""KBN-52: the verification report an attempt stored reads back at both doors.

docs/06 calls `get_attempts` the debrief history "for archaeology", and docs/04 says
the reviewer re-runs the commands an attempt reported (07-gate). Both are asking a
question no verb could answer: *did that attempt run the commands this card declared,
and what did each one say?* `attempts.verification_results` holds that answer and
neither door handed it over — the MCP door answered attempt, actor, status, outcome,
failure class and summary, the terminal the same set minus summary. A client holding
only verbs (docs/09: the board keeps no database door for clients) could not ask it.

The hole is not theoretical. While KBN-38 was under review, a read-only audit of this
board (`mode=ro`, no writes) found six stored items on two `done` cards that today's
shape guard would refuse: every one carries no `output_ref`, and five sit on an
attempt whose `outcome` is `success` with `ok: false` inside the report. They predate
the guard, so they are historical, and this card repairs none of them. What it does is
make them readable, which is what a reviewer needs in order to see them at all.

What this file pins, in the order docs/06 now states it:

* **the report reads back at both doors** — `get_attempts` and `kabanai attempt
  history --card <key>` answer the items the attempt stored, and the two answers are
  compared to **each other** and to the column as the board holds it, never to a
  literal copied out of the docs;
* **one parse behind both doors** — items that arrived through the terminal's typed
  `cmd|ok|output_ref` come back through the MCP door too, and items that arrived at the
  door come back at the terminal. That is only possible while one service function
  turns the stored text into items for both transports, which is what "from one service
  read" means;
* **nothing is repaired or re-judged** — an item stored with no `output_ref` reads back
  carrying no such key (not `""`, not `null`), a stored `ok: false` stays `false` even
  under an attempt whose `outcome` is `success`, and the attempt's own verdict is not
  rewritten to agree with the report. Stored order, no sort, no de-duplication;
* **an empty report is a fact** — a live attempt that reported nothing answers the
  column's server default `[]`, at both doors, which reports nothing rather than
  repairing something.

The planted items go straight at the column because no verb of this build can store an
item the KBN-38 guard would refuse; storing them as text is how the build before that
guard left them, and the read's job is to answer them as they stand.

A test that drives the CLI stays synchronous — the CLI runs its own event loop, so the
wire work is reached through `asyncio.run` around a helper (tests/test_mcp_tools.py).
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.mcp import Door
from kabanai.modules.attempts.service import find_attempt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The keys docs/03 types an item of `attempts.verification_results` to carry. The read
#: is a copy of the column, so an item answering fewer keys than this was stored
#: carrying fewer — the fact this file checks rather than fixes.
ITEM_FIELDS = {"cmd", "ok", "output_ref"}

#: Text planted straight at the column. This board no longer accepts such an item
#: through any verb — the KBN-38 guard refuses it at both doors — so the state the
#: earlier build left on six real rows can only be held the way that build held it, as
#: stored text. One statement, one column, never a composed one.
_PLANT = sa.text("update attempts set verification_results = :value where id = :attempt")

#: The commands a test's card declares, and what an honest attempt reports about each.
#: Declared first, reported second: the trust question is whether a report names the
#: declaration, so both halves are in the open here. The reported order is deliberately
#: neither the declared order nor an alphabetical one, so a read that re-cut the report
#: shows up in an assertion instead of passing unnoticed.
DECLARED = ("uv run pytest -q", "uv run ruff check .", "uv run pyright")
REPORTED = [
    {"cmd": "uv run ruff check .", "ok": True, "output_ref": "ruff: no errors found"},
    {"cmd": "uv run pyright", "ok": True, "output_ref": "pyright: 0 errors, 0 warnings"},
    {"cmd": "uv run pytest -q", "ok": True, "output_ref": "pytest: 190 passed"},
]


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


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str, *declared: str) -> str:
    """A card in `kaban` declaring verification commands, the way `card add` takes them."""

    argv = ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    for cmd in declared:
        argv += ["--verification", f"{cmd}|the card's own check"]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _claimed_at_terminal(call, key: str) -> str:
    """A live lease taken at the terminal: the attempt id a report is owed to."""

    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the claim: {err}"
    return str(body["attempt"])


def _reported(attempt: str) -> list:
    """What the board actually holds in the column, parsed: the original of the copy."""

    async def _read() -> list:
        async with readonly() as conn:
            row = await find_attempt(conn, attempt)
        return json.loads(row.verification_results)

    return asyncio.run(_read())


def _planted(attempt: str, items: list) -> list:
    """Store `items` as the attempt's report, past every verb of this build.

    Returns the same list, so a caller states one report and reads back another.
    """

    async def _write() -> None:
        async with transaction() as conn:
            await conn.execute(_PLANT, {"value": json.dumps(items), "attempt": attempt})

    asyncio.run(_write())
    return items


def _completed_at_terminal(call, attempt: str, items: list) -> None:
    """Close the attempt at the terminal, reporting `items` in the typed grammar."""

    argv = ["attempt", "complete", attempt, "--outcome", "success"]
    for item in items:
        argv += ["--verification", f"{item['cmd']}|ok|{item['output_ref']}"]
    code, _body, err = call(argv)
    assert code == 0, f"the board refused an honest report: {err}"


def _door_row(token: str, key: str, attempt: str) -> dict:
    """The MCP door's entry for one attempt, refusing loudly when it answers none."""

    rows = _call(token, "get_attempts", {"card_key": key})["attempts"]
    for row in rows:
        if row["attempt"] == attempt:
            return dict(row)
    raise AssertionError(f"the door answered no entry for {attempt}: {rows}")


def _terminal_row(call, key: str, attempt: str) -> dict:
    """The terminal's entry for the same attempt, from `kabanai attempt history`."""

    code, rows, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the terminal refused its own read: {err}"
    for row in rows:
        if row["attempt"] == attempt:
            return dict(row)
    raise AssertionError(f"the terminal answered no entry for {attempt}: {rows}")


def _doors_agree(door_row: dict, terminal_row: dict) -> None:
    """Every key the terminal answers is answered with the same value at the MCP door.

    Deliberately not "the two bodies are identical": the terminal answers no `summary`,
    that asymmetry is a card of its own (KBN-54), and this card changes no field set.
    What it owes is that one attempt does not mean two things depending on which door it
    was read through, so each key the terminal does answer is compared, and a key the
    MCP door alone answers is left to KBN-54 instead of asserted away here.
    """

    shared = {name: value for name, value in door_row.items() if name in terminal_row}
    assert shared == terminal_row, (
        "the two doors answer one attempt differently, so they are not one read path: "
        f"mcp={door_row} cli={terminal_row}"
    )


def test_the_stored_report_comes_back_at_both_doors(played, call) -> None:
    """the-report-reads-back-at-both-doors: what the attempt stored is what the doors say.

    The walk is the ordinary one, at the terminal: the card declares commands, its
    attempt reports them in the typed `cmd|ok|output_ref` grammar, and then both doors
    are asked what that attempt reported. Each answer is compared to the column as the
    board holds it, and the two are compared to each other — a door that
    reimplemented the parse would drift, and checking each against a literal written
    here would not notice.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "report-reader", 1)
    key = _card(call, "an attempt whose report has to be readable", *DECLARED)
    _to_ready(call, key)
    attempt = _claimed_at_terminal(call, key)
    _completed_at_terminal(call, attempt, REPORTED)

    stored = _reported(attempt)
    assert stored == REPORTED, f"the column does not hold the report as typed: {stored}"

    door_row = _door_row(worker, key, attempt)
    terminal_row = _terminal_row(call, key, attempt)
    assert door_row["verification_results"] == stored, (
        f"the MCP door did not hand back the report as stored: {door_row}"
    )
    assert terminal_row["verification_results"] == stored, (
        f"the terminal did not hand back the report as stored: {terminal_row}"
    )
    _doors_agree(door_row, terminal_row)

    # Every key docs/03 types an item with is there, with the value that was reported,
    # and in the reported order rather than in any order the read chose.
    for item in door_row["verification_results"]:
        assert set(item) == ITEM_FIELDS, f"a complete item answered other keys: {item}"
    assert [item["cmd"] for item in door_row["verification_results"]] == [
        item["cmd"] for item in REPORTED
    ], "the read re-ordered the report"
    assert _door_row(human, key, attempt)["verification_results"] == stored, (
        "the reviewer and the producer do not read one report, so the reviewer cannot "
        "ask the question the trust mechanism depends on"
    )


def test_items_that_arrived_at_the_door_come_back_at_the_terminal(played, call) -> None:
    """One parse behind both doors, not one parse per door.

    The same three facts arrive the other way round this time: reported through the
    door's JSON items rather than typed into the terminal's delimited flag, then read
    back through **both** doors. If each transport parsed the column its own way, this
    is the walk that shows it — the items would reach the terminal through a parse that
    had never seen the door's.
    """

    worker = _agent(call, "door-reporter", 1)
    key = _card(call, "a card worked and reported through the door", *DECLARED)
    _to_ready(call, key)
    answer = _call(worker, "claim_task", {"card_key": key})
    assert answer.get("stage") == "in_progress", f"the card could not be claimed: {answer}"
    attempt = str(answer["attempt"])
    assert (
        _call(
            worker,
            "complete_attempt",
            {"attempt_id": attempt, "outcome": "success", "verification_results": REPORTED},
        )["status"]
        == "completed"
    ), "the door refused a report it should have stored"

    stored = _reported(attempt)
    assert stored == REPORTED, f"the door's report did not reach the column as sent: {stored}"

    door_row = _door_row(worker, key, attempt)
    terminal_row = _terminal_row(call, key, attempt)
    assert door_row["verification_results"] == stored, (
        f"the door that took the report cannot hand it back: {door_row}"
    )
    assert terminal_row["verification_results"] == stored, (
        f"the terminal lost what the door stored: {terminal_row}"
    )
    _doors_agree(door_row, terminal_row)


def test_an_item_with_no_output_ref_reads_back_with_no_output_ref(played, call) -> None:
    """nothing-is-repaired-or-re-judged: the historical rows read as they stand.

    These are the items the KBN-38 review audit found on this board: an item naming a
    command and a verdict and no `output_ref`, several of them `ok: false` on an attempt
    that closed `success`. The read patches nothing — the key stays absent rather than
    arriving empty or `null`, because an empty `output_ref` would claim the command
    produced no output while the stored row says nobody recorded one. And the read
    re-judges nothing: the attempt keeps the `outcome` it closed with beside a report
    that contradicts it, which is the evidence a later reviewer needs to see.
    """

    worker = _agent(call, "historian", 1)
    key = _card(call, "a card whose attempt reported before the guard existed", *DECLARED)
    _to_ready(call, key)
    attempt = _claimed_at_terminal(call, key)
    _completed_at_terminal(call, attempt, REPORTED)

    planted = _planted(
        attempt,
        [
            {"cmd": "uv run pyright", "ok": False},
            {"cmd": "uv run pytest -q", "ok": True, "output_ref": "pytest: 190 passed"},
        ],
    )
    assert _reported(attempt) == planted, "the historical state did not reach the column"

    door_row = _door_row(worker, key, attempt)
    terminal_row = _terminal_row(call, key, attempt)
    for answer in (door_row, terminal_row):
        items = answer["verification_results"]
        assert items == planted, f"the read changed a stored item: {items}"
        first = items[0]
        assert "output_ref" not in first, f"the read filled a key the row never stored: {first}"
        assert set(first) == {"cmd", "ok"}, f"the item gained a key: {first}"
        assert first["ok"] is False, f"the read re-judged a reported verdict: {first}"
        assert len(items) == 2, f"the read dropped or merged a stored item: {items}"
    _doors_agree(door_row, terminal_row)
    assert door_row["outcome"] == "success", (
        f"the read rewrote the attempt's verdict to agree with its report: {door_row}"
    )


def test_a_live_attempt_that_reported_nothing_reads_an_empty_report(played, call) -> None:
    """`[]` is the column's server default, and both doors say so.

    A leased attempt has reported nothing yet, and docs/03 gives the column a default of
    `[]` for exactly that state. Answering the empty list is a fact about the attempt,
    not a repair and not a sign the read is unimplemented — which is why it is stated
    here rather than left to a reader who cannot tell the two apart. The card is left
    leased on purpose: this is the state an actor is in when it asks mid-flight.
    """

    worker = _agent(call, "midflight", 1)
    key = _card(call, "a card being worked right now", *DECLARED)
    _to_ready(call, key)
    attempt = _claimed_at_terminal(call, key)

    assert _reported(attempt) == [], "the board does not hold the default this column declares"
    door_row = _door_row(worker, key, attempt)
    terminal_row = _terminal_row(call, key, attempt)
    assert door_row["verification_results"] == [], (
        f"the door answered a live attempt with something other than the default: {door_row}"
    )
    assert terminal_row["verification_results"] == [], (
        "the terminal answered a live attempt with something other than the default: "
        f"{terminal_row}"
    )
    _doors_agree(door_row, terminal_row)
    assert door_row["status"] == "leased", f"the read is not about the live attempt: {door_row}"


def test_order_repeats_and_verdicts_survive_the_read(played, call) -> None:
    """Stored order kept, repeats kept, verdicts untouched — a copy, not a set.

    The report here repeats one command with two different verdicts and puts a `false`
    beside a `true`. A read that sorted, de-duplicated or collapsed it would answer the
    trust question with a summary instead of with the evidence, and a read that flipped
    a verdict would help a card through `review_queue` on a fact nobody reported. The
    declared set is covered either way — presence is what the close asks, not verdict
    (docs/06 `INCOMPLETE_VERIFICATION`) — so this separates the copy from a
    re-derivation.
    """

    worker = _agent(call, "order-keeper", 1)
    key = _card(call, "a card whose report repeats a command", "uv run pytest -q", "uv run pyright")
    _to_ready(call, key)
    answer = _call(worker, "claim_task", {"card_key": key})
    assert answer.get("stage") == "in_progress", f"the card could not be claimed: {answer}"
    attempt = str(answer["attempt"])
    repeats = [
        {"cmd": "uv run pyright", "ok": False, "output_ref": "pyright: 2 errors, 0 warnings"},
        {"cmd": "uv run pytest -q", "ok": True, "output_ref": "pytest: 190 passed"},
        {"cmd": "uv run pyright", "ok": True, "output_ref": "pyright: 0 errors, 0 warnings"},
    ]
    assert (
        _call(
            worker,
            "complete_attempt",
            {"attempt_id": attempt, "outcome": "success", "verification_results": repeats},
        )["status"]
        == "completed"
    ), "the door refused a command it honestly reported as failing"

    stored = _reported(attempt)
    assert [item["ok"] for item in stored] == [False, True, True], (
        f"the column itself lost a reported verdict: {stored}"
    )

    door_row = _door_row(worker, key, attempt)
    terminal_row = _terminal_row(call, key, attempt)
    assert door_row["verification_results"] == stored, (
        f"the door re-cut the report: {door_row['verification_results']} vs {stored}"
    )
    assert terminal_row["verification_results"] == stored, (
        f"the terminal re-cut the report: {terminal_row['verification_results']} vs {stored}"
    )
    _doors_agree(door_row, terminal_row)
    for answer in (door_row, terminal_row):
        items = answer["verification_results"]
        assert len(items) == 3, f"the read de-duplicated a repeated command: {items}"
        assert [item["cmd"] for item in items] == [item["cmd"] for item in repeats], (
            f"the read re-ordered the report: {items}"
        )
        assert [item["ok"] for item in items] == [False, True, True], (
            f"the read re-judged a verdict: {items}"
        )
