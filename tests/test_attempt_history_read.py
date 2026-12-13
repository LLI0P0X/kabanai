"""KBN-54: the attempt history as one item at all three doors.

docs/06's `get_attempts` row carried the asymmetry as a designed state: "the
parse is shared, the projections are not, and each door's own field set stays
as it is today" — the MCP door answered the debrief `summary`, the terminal
answered the same eight keys minus it, and the REST route answered the whole
`AttemptRow` by `model_dump`. The owner's ruling (2026-12-13, on the card)
amended that sentence — legitimacy 3, a spec change: one caller-facing item,
one field set, answered the same at every door that answers the history. The
terminal gains `summary`; the REST sibling `GET /cards/{key}/attempts` answers
the same item instead of the whole row; the projection is built in
`attempts.service.history_items`, the one place every transport calls.

What this file pins, one acceptance item per test:

* **one-answer-two-doors** — one attempt history item, one field set, answered
  the same at the terminal and at the MCP door; the ruling adds the REST door
  to the walk, so all three bodies are compared verbatim between doors, the
  way `tests/test_card_comments_read.py` compares them, and never to a literal
  copied out of a doc. The walk ends on the scan: damage planted as stored
  text, past every verb of this board, still refuses the whole history at all
  three doors with one body — the projection moved and the scan must not have
  — and the restored column answers the one body again.
* **the-debrief-reads-at-the-terminal** — the terminal answers the summary the
  door already answers. The ruling takes this branch, so the docs alternative
  (a narrower terminal field set named on purpose) is not built.

`GET /attempts/{ref}` is not walked here and was left as the whole-row dump:
it answers the stored row by id, not the card's history, so it is not one of
the doors that answer the history. The recorded narrower reading and its
reasons live in the KBN-54 card comment.

The damage is planted as **stored text**, one `sa.text` statement, inside the
fixture's own transaction — the precedent `tests/test_column_consult_guard.py`
set, walked here by `tests/test_attempt_column_refusal.py` for the scan
itself. A test that drives the CLI stays synchronous: the CLI runs its own
event loop, so the wire work is reached through `asyncio.run` around a helper.
Every board read goes through a board verb, and every query is scoped to one
project.
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from kabanai.modules.attempts.service import find_attempt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The debrief text the walk files and the terminal must now answer: what the
#: actor typed, compared back from the column as the board holds it — never a
#: literal copied out of a doc.
_SUMMARY = "the streaming path fights the retry wrapper; needs an Uploader protocol first"

#: The branch the walk's debrief reports, so the item's `pointers` answers an
#: object the walk itself filed rather than the column's `{}` default.
_POINTERS = {"branch": "kaban/KBN-54-walk"}

#: Damage written straight at an attempt's `pointers` column, past every verb
#: of this board: a bare word parses as neither the JSON docs/03 declares for
#: the column nor anything else, and parsing as neither is the whole of the
#: damage (the precedent `tests/test_column_consult_guard.py` set).
_DAMAGE = sa.text("update attempts set pointers = :value where id = :attempt")


def _plant_pointers(attempt: str, text: str) -> None:
    """Write `text` straight at the attempt's pointers column, past every verb."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE, {"value": text, "attempt": attempt})

    asyncio.run(write())


def _stored_pointers(attempt: str) -> str:
    """The pointers text the board holds for this attempt, read through the service."""

    async def read() -> str:
        async with readonly() as conn:
            row = await find_attempt(conn, attempt)
        return row.pointers

    return asyncio.run(read())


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


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the same shape the door renders."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _worked(call, key: str, summary: str) -> str:
    """Claim the card at the terminal, file the debrief, hand back the attempt id."""

    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(body["attempt"])
    code, _body, err = call(
        [
            "attempt",
            "debrief",
            attempt,
            "--class",
            "too_hard",
            "--summary",
            summary,
            "--pointers-json",
            json.dumps(_POINTERS),
        ]
    )
    assert code == 0, f"the board refused the debrief: {err}"
    return attempt


def _rest_served() -> TestClient:
    """A TestClient over its own server instance, so its door is its own too."""

    application, _door = create_app()
    return TestClient(application)


def _rest_bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_one_answer_two_doors(played, call) -> None:
    """Acceptance `one-answer-two-doors`: one item, one field set, three doors, one body.

    The walk is the ordinary one at the terminal — the card is claimed, worked
    and debriefed — and then all three doors that answer the history are asked
    for it: `kabanai attempt history --card`, the MCP door's `get_attempts`,
    and the REST sibling `GET /cards/{key}/attempts`. The bodies are compared
    verbatim between doors, and the entry's values are the facts the walk
    itself filed — the summary as typed, the pointers as reported — never a
    literal copied out of a doc.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "history-reader", 1)

    _to_ready(call, "KBN-1")
    attempt = _worked(call, "KBN-1", _SUMMARY)

    # Read the history at the terminal.
    code, terminal_rows, err = call(["attempt", "history", "--card", "KBN-1"])
    assert code == 0, f"the terminal refused its own read: {err}"
    assert len(terminal_rows) == 1, f"expected 1 entry, got {len(terminal_rows)}"

    # Read it at the MCP door.
    at_door = _call(worker, "get_attempts", {"card_key": "KBN-1"})
    assert "error" not in at_door, f"the door refused the same ask: {at_door}"
    door_rows = at_door["attempts"]

    # Read it at the REST sibling.
    with _rest_served() as client:
        found = client.get("/cards/KBN-1/attempts", headers=_rest_bearer(human))
        assert found.status_code == 200, (
            f"REST refused the read: {found.status_code} {found.text}"
        )
        rest_rows = found.json()

    # One body at all three doors, compared verbatim between them: the
    # terminal, the door and the REST sibling answer one ask alike, so no
    # transport builds its own view of the item.
    assert terminal_rows == rest_rows, (
        f"the terminal and the REST sibling do not answer one ask alike:\n"
        f"terminal={terminal_rows}\nrest={rest_rows}"
    )
    assert door_rows == terminal_rows, (
        f"the MCP door does not answer one ask alike:\n"
        f"door={door_rows}\nterminal={terminal_rows}"
    )

    # The entry names the attempt and the facts the walk filed: the summary as
    # typed and the pointers as reported, copied from the columns as stored.
    entry = terminal_rows[0]
    assert entry["attempt"] == attempt, entry
    assert "summary" in entry, f"the shared item dropped the debrief summary: {entry}"
    assert entry["summary"] == _SUMMARY, entry
    assert "pointers" in entry, f"the shared item dropped the reported pointers: {entry}"
    assert entry["pointers"] == _POINTERS, entry

    # The scan stays intact behind the moved projection: damage planted as
    # stored text, past every verb of this board, still refuses the whole
    # history at all three doors with one body — the guard consults the column
    # of every row before any cut, and the projection copied nothing around
    # it — and the restored column answers the one body again.
    stored = _stored_pointers(attempt)
    _plant_pointers(attempt, "not-json")

    code, _body, err = call(["attempt", "history", "--card", "KBN-1"])
    assert code == 1, "the terminal accepted damaged text the projection must not answer"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", at_terminal
    assert at_terminal["details"] == {
        "malformed": [{"card": "KBN-1", "column": "pointers", "attempt": attempt}],
        "count": 1,
    }, at_terminal

    at_door = _door_error(_call(worker, "get_attempts", {"card_key": "KBN-1"}))
    assert at_door == at_terminal, (
        f"the MCP door refused the damage differently:\n{at_door}\n{at_terminal}"
    )

    with _rest_served() as client:
        found = client.get("/cards/KBN-1/attempts", headers=_rest_bearer(human))
    assert found.status_code == REFUSAL_STATUS, (
        f"the REST sibling did not propagate the refusal: {found.status_code}"
    )
    at_rest = dict(found.json()["error"])
    assert at_rest == at_terminal, (
        f"the REST sibling refused the damage differently:\n{at_rest}\n{at_terminal}"
    )

    # The only repair is at the store: the well-formed text the verb wrote,
    # restored, and the one body answers again at the terminal.
    _plant_pointers(attempt, stored)
    code, restored_rows, err = call(["attempt", "history", "--card", "KBN-1"])
    assert code == 0, f"the terminal refused the restored history: {err}"
    assert restored_rows == terminal_rows, (
        f"the restored board does not answer the one body again:\n{restored_rows}"
    )


def test_the_debrief_reads_at_the_terminal(played, call) -> None:
    """Acceptance `the-debrief-reads-at-the-terminal`: the summary, at the terminal.

    docs/02 says an agent reads the debrief summaries before it retries, and
    the MCP door always answered them; the terminal's projection carried no
    `summary`, so the escalation text an actor most needed after a failure was
    readable at the door and missing from the terminal's structured read
    (KBN-67 named the concrete cost). The ruling takes this branch: the
    terminal answers the summary the door already answers — the docs
    alternative, a narrower terminal field set named on purpose, is not built.
    """

    worker = _agent(call, "debrief-reader", 1)

    _to_ready(call, "KBN-1")
    _worked(call, "KBN-1", _SUMMARY)

    code, terminal_rows, err = call(["attempt", "history", "--card", "KBN-1"])
    assert code == 0, f"the terminal refused its own read: {err}"
    assert len(terminal_rows) == 1, terminal_rows

    at_door = _call(worker, "get_attempts", {"card_key": "KBN-1"})
    assert "error" not in at_door, f"the door refused the same ask: {at_door}"
    door_rows = at_door["attempts"]

    # The terminal answers the summary the door answers — the text as filed,
    # in the same item the door answers, so one attempt cannot mean two things
    # depending on which door the actor works at.
    assert "summary" in terminal_rows[0], (
        f"the terminal does not answer the debrief summary: {terminal_rows[0]}"
    )
    assert terminal_rows[0]["summary"] == _SUMMARY, (
        f"the terminal answers the debrief summary with other text: {terminal_rows[0]}"
    )
    assert door_rows[0]["summary"] == _SUMMARY, door_rows[0]
    assert terminal_rows == door_rows, (
        f"the two doors do not answer one item alike:\n"
        f"terminal={terminal_rows}\ndoor={door_rows}"
    )