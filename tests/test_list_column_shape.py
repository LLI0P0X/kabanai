"""KBN-46: a list column is refused in the shape docs/03 gives that column.

Both doors carry `acceptance`, `verification`, `context_pointers` and `labels` as
JSON **text** (docs/06 `update_card`, KBN-45), and docs/03 types what that text
must parse to — `labels` an array of strings, the other three an array of objects
carrying the keys docs/04 renders (`id`/`text`, `cmd`, `path`). Nothing checked
that claim, and each way of breaking it ended worse than a refusal:

* a **real array** — legal for an MCP `dict` argument — reached the driver, which
  cannot bind a Python list: `sqlite3.ProgrammingError` at the terminal and an
  SDK-level tool error with an empty body at the door, so the caller got no code,
  no `details` and nothing to act on;
* a plain **non-JSON string** was accepted and written, and the row read back
  badly from then on: `card show` and `get_card_raw` raised an unhandled
  `JSONDecodeError`, and `card show --payload` simply stopped printing the section
  the damaged column feeds — the `VERIFICATION` section being exactly what the
  `review_queue` entry gate reads (docs/02), so a damaged row looked like a card
  with no declared gate.

What this file pins, in the order docs/06 now states it:

* **the write half refuses by name** — `MALFORMED_ARGUMENT` with `details.field`,
  `details.expected` and `details.received`, for a real list, for text that is not
  JSON, for JSON of the wrong shape, and for an item missing a rendered key;
* **before anything is written** — the row, the `card.updated` feed copy and
  `cards.updated_at` are compared before and after, and none of them moved;
* **both doors, one guard** — the terminal's `--acceptance lonely-id` and the
  door's equivalent text answer the **same body**, because the shape is read in
  `cards.service.update`, which both doors call, and no transport holds a check;
* **the read half is a named refusal too** — a row damaged by the build that
  existed before this guard answers `MALFORMED_COLUMN` naming the card and the
  column at all three reads, never a traceback and never an answer with the
  column left out;
* **valid text still lands** — `["alpha"]` and the empty `[]` spelled as text are
  still accepted, so the guard refuses shapes and not the encoding.
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: Damage written straight at a column. This board no longer accepts such a value
#: through any verb — that is the guard under test — so the state a read has to
#: answer is planted the only way left, which is also how the previous build left
#: it: as stored text. One statement per column, never a composed one.
_DAMAGE = {
    "labels": sa.text("update cards set labels = :value where id = :card"),
    "verification": sa.text("update cards set verification = :value where id = :card"),
}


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


def _raw(token: str, key: str) -> dict:
    """The exact row, JSON columns parsed — the door's `get_card_raw`, uncapped."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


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


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _poison(card_id: str, column: str, value: str) -> None:
    """Write damaged text into one column, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE[column], {"value": value, "card": card_id})

    asyncio.run(write())


def test_a_real_array_refuses_by_name_at_the_door(played, call) -> None:
    """`real-array-refuses-by-name`: the driver never sees the value.

    A real list is a legal value for an MCP `dict` argument, so it reaches the
    service, which is where the shape is declared to be read (docs/06
    06-conventions, KBN-46). The answer that used to follow was a
    `ProgrammingError` from the driver — no code, no `details`, nothing the caller
    could act on — and the refusal that replaces it names the column, the shape
    docs/03 gives it and the value that was sent.
    """

    human = str(played["tokens"]["kaban"])
    before = _raw(human, "KBN-1")
    feed = _feed(call)

    for column, value in (
        ("labels", ["alpha"]),
        # A refiner field as well, so the refusal is not a fact about one column.
        ("acceptance", [{"id": "a1", "text": "an acceptance", "verify": "uv run pytest -q"}]),
        ("context_pointers", [{"path": "docs/06-mcp-api.md"}]),
    ):
        error = _door_error(
            _call(human, "update_card", {"card_key": "KBN-1", "fields": {column: value}})
        )
        assert error["code"] == "MALFORMED_ARGUMENT", f"the door refused without a name: {error}"
        details = error["details"]
        assert details["field"] == column, f"the refusal does not name the column: {details}"
        assert "array" in details["expected"], f"the refusal names no shape: {details}"
        assert details["received"] == value, f"the refusal lost what was sent: {details}"

    # And the refused edit wrote nothing at all: no column, no feed row, no bump.
    assert _raw(human, "KBN-1") == before, "a refused update moved the row"
    assert _feed(call) == feed, "a refused update touched the feed"


def test_malformed_text_refuses_before_anything_is_written(played, call) -> None:
    """`malformed-text-refused-before-write`: text is checked, not trusted.

    The three ways a text value can fail docs/03's shape all refuse: not JSON at
    all, JSON of the wrong shape, and an array of objects missing a key the
    payload render indexes. The last one is the quiet poison: it parses, the write
    lands, and the crash arrives at the next read of the card — on the very
    `limits.card_payload_tokens` render that runs inside this same call.
    """

    human = str(played["tokens"]["kaban"])
    before = _raw(human, "KBN-1")
    feed = _feed(call)

    for column, value, expected in (
        ("labels", "alpha", "string"),
        ("labels", '{"tag": "alpha"}', "array"),
        ("labels", '["alpha", 3]', "string"),
        ("verification", "{}", "array"),
        ("verification", "[{}]", "cmd"),
        ("acceptance", '[{"id": "a1"}]', "text"),
    ):
        error = _door_error(
            _call(human, "update_card", {"card_key": "KBN-1", "fields": {column: value}})
        )
        assert error["code"] == "MALFORMED_ARGUMENT", f"no named refusal for {value}: {error}"
        details = error["details"]
        assert details["field"] == column, f"the refusal names the wrong field: {details}"
        assert expected in details["expected"], f"the shape words are wrong: {details}"
        assert details["received"] == value, f"the refusal lost what was sent: {details}"

    assert _raw(human, "KBN-1") == before, "a refused update moved the row"
    assert _feed(call) == feed, "a refused update touched the feed"

    # The guard refuses shapes, not the encoding docs/06 chose: well-formed text
    # still lands, and the empty list spelled as text still clears a column
    # (that clearing is the door's alone, and stays its alone). The stage is read
    # off the row rather than written as a literal, so this asserts the edit, not
    # where the fixture card happens to sit.
    landed = _call(human, "update_card", {"card_key": "KBN-1", "fields": {"labels": '["alpha"]'}})
    assert "error" not in landed, f"well-formed text was refused: {landed}"
    assert landed["key"] == "KBN-1" and landed["fields"] == ["labels"]
    assert _raw(human, "KBN-1")["labels"] == ["alpha"]
    cleared = _call(human, "update_card", {"card_key": "KBN-1", "fields": {"labels": "[]"}})
    assert "error" not in cleared, f"the door refused to clear the labels: {cleared}"
    assert cleared["fields"] == ["labels"]
    assert _raw(human, "KBN-1")["labels"] == []


def test_both_doors_answer_one_guard_with_one_body(played, call) -> None:
    """`one-write-path-kept`: the shape check is not a transport detail.

    The terminal builds its list flags as JSON text, so it can send a wrongly
    *shaped* list — `--acceptance lonely-id`, an item with an id and no text —
    which is the same ask the door carries as `fields`. The two bodies are
    compared to **each other**, never to a literal written here: an equal pair is
    the proof that one `cards.service.update` read the grammar for both, and that
    neither door holds a check of its own.
    """

    typed = call(["card", "update", "KBN-1", "--actor", "llipox", "--acceptance", "lonely-id"])
    at_terminal = _terminal_error(typed[2])
    at_door = _door_error(
        _call(
            str(played["tokens"]["kaban"]),
            "update_card",
            {"card_key": "KBN-1", "fields": {"acceptance": '[{"id": "lonely-id"}]'}},
        )
    )
    assert typed[0] == 1, f"the terminal accepted a malformed list column: {typed}"
    assert at_terminal == at_door, f"the two doors refuse differently:\n{at_door}\n{at_terminal}"
    assert at_door["code"] == "MALFORMED_ARGUMENT"
    assert at_door["details"]["field"] == "acceptance"

    # And nothing about that refused ask reached the row or the feed.
    human = str(played["tokens"]["kaban"])
    row = _raw(human, "KBN-1")
    assert row["acceptance"] == [], f"the refused edit left acceptance behind: {row['acceptance']}"
    assert not any(
        "lonely" in json.dumps(entry) for entry in _feed(call)
    ), "the refused edit reached the feed"


def test_a_poisoned_row_answers_its_own_failure_at_every_read(played, call) -> None:
    """`poisoned-row-reads-name-their-own-failure`: a bad row reads as a refusal.

    The build before this guard wrote such rows, so they exist as state, and each
    read of one used to fail in its own way: `kabanai card show` and
    `get_card_raw` raised an unhandled `JSONDecodeError` out of the transport, and
    the payload view dropped the section the damaged column feeds. All three now
    answer `MALFORMED_COLUMN` naming the card and the column, so the caller knows
    which column of which card to re-type.

    The payload view reads `context_pointers`, `acceptance` and `verification`;
    the compact projection reads `labels` and `flags`. Each ask is damaged in a
    column that ask actually parses — a claim about the payload view cannot be
    proven by breaking a column it never renders.
    """

    human = str(played["tokens"]["kaban"])
    card_id = _raw(human, "KBN-1")["id"]
    _poison(card_id, "labels", "alpha")

    code, _body, err = call(["card", "show", "KBN-1"])
    assert code == 1, "the terminal printed a traceback over an unparseable column"
    terminal = _terminal_error(err)
    assert terminal["code"] == "MALFORMED_COLUMN", f"the read refused without a name: {terminal}"
    assert terminal["details"] == {"card": "KBN-1", "column": "labels"}, terminal

    at_door = _door_error(_call(human, "get_card_raw", {"card_key": "KBN-1"}))
    assert at_door == terminal, f"the two doors read the damage differently:\n{at_door}\n{terminal}"

    # `labels` is not part of the payload view, so that view is still answerable:
    # the refusal tracks the column the ask parses, it does not quarantine the row.
    code, body, err = call(["card", "show", "KBN-1", "--payload"])
    assert code == 0, f"the payload view refused a column it never renders: {err}"
    assert body["key"] == "KBN-1" and body["payload"]

    # The column the payload view does render, damaged the same way: the ask
    # refuses as a whole rather than answering a card whose VERIFICATION section
    # silently vanished — the section the `review_queue` entry gate reads.
    _poison(card_id, "verification", "not json")
    code, body, err = call(["card", "show", "KBN-1", "--payload"])
    assert code == 1, f"the payload view dropped a column instead of refusing: {body}"
    read = _terminal_error(err)
    assert read["code"] == "MALFORMED_COLUMN", f"the read refused without a name: {read}"
    assert read["details"] == {"card": "KBN-1", "column": "verification"}, read
    at_door = _door_error(_call(human, "get_card", {"card_key": "KBN-1"}))
    assert at_door == read, f"the two doors read the damage differently:\n{at_door}\n{read}"


def test_a_damaged_column_is_repaired_by_the_call_that_now_refuses_it(played, call) -> None:
    """The named refusal leaves the caller a way in, and the repair is honest.

    A replacement writes no reading of the value it overwrites, so the repair of a
    damaged column is the same `update_card` / `card update` call that now refuses
    malformed text — carrying well-formed text for that column. An edit to a
    *different* column while the damaged one is still there is refused too, and
    named as the damaged column: the payload render that measures the cap reads
    it, and a card that cannot be read is not editable in the dark.
    """

    human = str(played["tokens"]["kaban"])
    card_id = _raw(human, "KBN-1")["id"]
    _poison(card_id, "verification", "{}")

    code, _body, err = call(["card", "update", "KBN-1", "--actor", "llipox", "--label", "shape"])
    assert code == 1, "an edit was made in the dark over an unreadable column"
    blocked = _terminal_error(err)
    assert blocked["code"] == "MALFORMED_COLUMN", f"not a named refusal: {blocked}"
    assert blocked["details"] == {"card": "KBN-1", "column": "verification"}, blocked

    code, body, err = call(
        ["card", "update", "KBN-1", "--actor", "llipox", "--verification", "uv run pytest -q"]
    )
    assert code == 0, f"the repair of the damaged column was refused: {err}"
    assert body["fields"] == ["verification"]
    row = _raw(human, "KBN-1")
    assert row["verification"] == [{"cmd": "uv run pytest -q"}], row["verification"]
    code, body, err = call(["card", "show", "KBN-1", "--payload"])
    assert code == 0, f"the repaired card is still unreadable: {err}"
    assert "VERIFICATION: $ uv run pytest -q" in body["payload"]
