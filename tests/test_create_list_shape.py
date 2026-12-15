"""KBN-48: a list column's shape is read when a card is **created**, not only when it is edited.

KBN-46 put a guard on the four list columns (`labels`, `acceptance`,
`verification`, `context_pointers`) — docs/03 types each of them, and docs/06
says the guard reads that type "before anything of the edit is written". It
named one path. The other path writes the same four columns:
`kabanai card add` → `cards.service.create` renders whatever it is handed into
the JSON text the column holds and stored it unread, so a card could be **born**
with a column the board cannot read back. The three ways that happens are the
three this file refuses, and each one used to end the same way KBN-46 recorded
for an edit: `card show --payload`, `get_card_raw` and the
`limits.card_payload_tokens` render that runs inside this very create all index
`id`/`text`, `cmd` and `path`, so the crash arrives at the next read of a card
whose writing answered success — and `VERIFICATION` is the section the
`review_queue` entry gate reads, so the damaged card also looks like a card with
no declared gate.

What this file pins, in the order docs/06 now states it (06-conventions, the
create side of the list-column case, and the `update_card` row):

* **`create-refuses-shape`** — an object where docs/03 declares an array, an item
  missing a key the payload render indexes, and a label that is not a string are
  each refused `MALFORMED_ARGUMENT` naming the `field`, the `expected` shape and
  the `received` value;
* **`refused-create-writes-nothing`** — no row, no `card.created` feed copy and no
  consumed card number: the next accepted create gets the number the refused ask
  did not earn, which is what its key shows;
* **`one-check-two-paths`** — the create answer and the update answer to the same
  badly shaped list are compared **to each other**, at the terminal and at the
  door, and they are the same body, because one `require_list_shape` reads the
  rendered text on both paths;
* **the guard refuses shapes, not the encoding** — a create carrying a well-formed
  `id|text`, `cmd` and `path` still lands, and `get_card_raw` parses every column
  back.

Two of the three asks cannot be typed at any door, and that is a fact about the
transport rather than a gap in the proof: the terminal's list flags always build
strings and always fill the first field of an item, and at M1 there was **no MCP
tool that creates a card** (`create_subtask` was the declared boundary of
docs/06's table). KBN-74 built the tool at M2 over the same `cards.service.create`
— the function `kabanai card add` itself calls, and the only create path this
board has — and it still cannot carry those two asks: its schema types
`acceptance` as an array of objects, and its row takes no `labels`. So those two
asks go to `cards.service.create`, while the item-missing-`text` ask is driven
through the terminal end to end (and through the built tool, to the same body,
in tests/test_create_subtask.py).
"""

import asyncio
import json
from typing import Any

import httpx2
import pytest
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.core.errors import Rejected, refusal
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.cards.service import create as create_card
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The badly shaped asks, spelled once each. `received` is asserted against the
#: JSON **text** the column would have held, which is what the create path hands
#: the guard and what the edit path is handed directly — the reason a create
#: refusal and an edit refusal are the same body instead of two wordings.
_OBJECT_NOT_AN_ARRAY: Any = {"cmd": "uv run pytest -q"}
_OBJECT_TEXT = '{"cmd": "uv run pytest -q"}'
_ITEM_WITHOUT_TEXT: list[dict] = [{"id": "lonely-id"}]
_ITEM_WITHOUT_TEXT_TEXT = '[{"id": "lonely-id"}]'
_LABEL_THAT_IS_NOT_A_STRING: list[Any] = ["shape", 3]
_LABEL_TEXT = '["shape", 3]'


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


def _rendered(exc: BaseException) -> dict:
    """The body a service refusal would carry to a caller, through the board's renderer.

    `core.errors.refusal` is the one renderer every transport uses (CLI stderr,
    REST body, MCP tool result), so a service-level ask and a door ask can be
    compared verbatim instead of being described twice.
    """

    assert isinstance(exc, Rejected), f"the create failed as something unnamed: {exc!r}"
    return dict(refusal(exc)["error"])


def _rows(call) -> list:
    """This project's cards, through the board's own read — never an empty comparison."""

    code, body, err = call(["card", "list", "--project", "kaban"])
    assert code == 0, f"the board refused its own card list: {err}"
    assert body, "the fixture board carries no card to compare"
    return list(body)


def _feed(call) -> list:
    """This project's feed, through the board's own read."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _create(**columns: Any) -> dict:
    """One `cards.service.create` call: the function `kabanai card add` itself calls.

    Opened in the board's own transaction, so a refusal rolls back the way a
    door's does, and the key it answers is the key a create actually minted.
    """

    title = str(columns.pop("title", "a card whose list column is badly shaped"))

    async def run() -> dict:
        async with transaction() as conn:
            row = await create_card(
                conn,
                project_ref="kaban",
                actor_id=(await actor_of(conn, "llipox")).id,
                title=title,
                **columns,
            )
            return {"key": row.key, "stage": row.stage}

    return asyncio.run(run())


def _create_refused(**columns: Any) -> dict:
    """The refusal a service-level create answered, or a loud fail if it stored the row."""

    with pytest.raises(Rejected) as caught:
        answer = _create(**columns)
        raise AssertionError(f"the create stored a badly shaped column: {answer}")
    return _rendered(caught.value)


def test_a_terminal_create_refuses_an_item_missing_a_rendered_key(played, call) -> None:
    """`create-refuses-shape`, typed at the door a human actually uses.

    `--acceptance lonely-id` is the badly shaped ask the terminal can build: the
    `id|text|verify` parser leaves a missing tail part absent rather than
    inventing one, so the item carries an `id` and no `text` — the very key
    docs/04's payload render indexes. This build stores that, and the card reads
    back broken from then on; the spec refuses it at the service below the
    parser, which this card leaves exactly as it is.
    """

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a card born with a broken gate",
            "--acceptance",
            "lonely-id",
        ]
    )
    assert code == 1, f"the create stored a list item with no text: {body}"
    refused = _terminal_error(err)
    assert refused["code"] == "MALFORMED_ARGUMENT", f"the create refused without a name: {refused}"
    details = refused["details"]
    assert details["field"] == "acceptance", f"the refusal names the wrong column: {details}"
    assert "text" in details["expected"], f"the refusal names no shape: {details}"
    assert details["received"] == _ITEM_WITHOUT_TEXT_TEXT, (
        f"the refusal lost what was sent: {details}"
    )


def test_a_create_refuses_an_object_where_docs03_declares_an_array(played, call) -> None:
    """`create-refuses-shape`, second half: an object in an array's place.

    No door of this build can type that at create — the terminal's list flags
    always build a list, and M1 has no MCP create tool — so the ask goes to the
    service that owns the write, which is where docs/06 puts the guard. A
    non-empty object is what carries the case: `verification or []` turns an
    empty one into an empty list before anything reads it, and empty values in
    these columns are another card's question (KBN-51).
    """

    before = _rows(call)
    refused = _create_refused(
        title="a card whose verification is an object", verification=_OBJECT_NOT_AN_ARRAY
    )
    assert refused["code"] == "MALFORMED_ARGUMENT", f"not the named refusal: {refused}"
    details = refused["details"]
    assert details["field"] == "verification", f"the refusal names the wrong column: {details}"
    assert "array" in details["expected"], f"the refusal names no shape: {details}"
    assert details["received"] == _OBJECT_TEXT, f"the refusal lost what was sent: {details}"
    assert _rows(call) == before, "a refused create wrote a row"


def test_a_create_refuses_a_label_that_is_not_a_string(played, call) -> None:
    """`create-refuses-shape`, third half: a number sitting in a label's place.

    docs/03 types `labels` as an array of **strings**, and this module's render
    and the `card list --label` filter both treat an entry as text, so a stored
    `3` is a row whose next read answers something other than what was asked.
    """

    before = _rows(call)
    refused = _create_refused(
        title="a card whose label is not a string", labels=_LABEL_THAT_IS_NOT_A_STRING
    )
    assert refused["code"] == "MALFORMED_ARGUMENT", f"not the named refusal: {refused}"
    details = refused["details"]
    assert details["field"] == "labels", f"the refusal names the wrong column: {details}"
    assert "string" in details["expected"], f"the refusal names no shape: {details}"
    assert details["received"] == _LABEL_TEXT, f"the refusal lost what was sent: {details}"
    assert _rows(call) == before, "a refused create wrote a row"


def test_create_and_update_answer_one_guard_with_one_body(played, call) -> None:
    """`one-check-two-paths`: the same badly shaped list, four ways, one answer.

    The ask is one item with an `id` and no `text`, sent as a create at the
    terminal, as a create at the service, as an update at the terminal and as an
    update at the door. The four bodies are compared to **each other**, never to
    a literal copied out of the docs: an equal set is the proof that one
    `require_list_shape` read the grammar on both write paths, that neither
    transport holds a check of its own, and that no new code name was needed for
    the create half.
    """

    at_create = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a create and an update, one ask",
            "--acceptance",
            "lonely-id",
        ]
    )
    assert at_create[0] == 1, f"the create accepted a malformed list column: {at_create[1]}"
    created_terminal = _terminal_error(at_create[2])
    created_service = _create_refused(
        title="a create and an update, one ask", acceptance=_ITEM_WITHOUT_TEXT
    )
    updated_terminal = _terminal_error(
        call(["card", "update", "KBN-1", "--actor", "llipox", "--acceptance", "lonely-id"])[2]
    )
    updated_door = _door_error(
        _call(
            str(played["tokens"]["kaban"]),
            "update_card",
            {"card_key": "KBN-1", "fields": {"acceptance": _ITEM_WITHOUT_TEXT_TEXT}},
        )
    )

    assert created_terminal == created_service, (
        f"the same ask refuses differently on the two create doors:"
        f"\n{created_service}\n{created_terminal}"
    )
    assert created_terminal == updated_terminal == updated_door, (
        f"create and update refuse the same list with different bodies:"
        f"\ncreate at the terminal: {created_terminal}"
        f"\nupdate at the terminal: {updated_terminal}"
        f"\nupdate at the door:     {updated_door}"
    )
    assert updated_door["code"] == "MALFORMED_ARGUMENT"
    assert updated_door["details"] == {
        "field": "acceptance",
        "expected": created_service["details"]["expected"],
        "received": _ITEM_WITHOUT_TEXT_TEXT,
    }


def test_a_refused_create_writes_no_row_no_event_and_no_card_number(played, call) -> None:
    """`refused-create-writes-nothing`: a refused create consumes nothing.

    The guard runs before the number is minted, so nothing has to be undone: the
    sequence never held a number this card used, and the next accepted create
    gets it. The cap-side sibling (tests/test_budget_caps.py) proves the other
    ordering — a refusal that *follows* the mint keeps the sequence whole by
    rolling the transaction back — and both observables come out the same, which
    is the point of comparing the **key** rather than a counter.
    """

    before = _rows(call)
    feed = _feed(call)
    highest = max(int(str(row["key"]).rsplit("-", 1)[1]) for row in before)
    next_key = f"KBN-{highest + 1}"

    refused = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a card this board refused to create",
            "--label",
            "shape-check",
            "--acceptance",
            "lonely-id",
        ]
    )
    assert refused[0] == 1, f"the create stored the row: {refused[1]}"
    assert _terminal_error(refused[2])["code"] == "MALFORMED_ARGUMENT"

    after = _rows(call)
    assert after == before, f"a refused create wrote a row: {after}"
    assert _feed(call) == feed, "a refused create reached the feed"
    assert not any(
        "refused to create" in json.dumps(entry) for entry in _feed(call)
    ), "the refused create wrote a feed row"

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a card this board accepted",
            "--label",
            "shape-check",
            "--acceptance",
            "a1|an acceptance",
        ]
    )
    assert code == 0, f"the create after the refusal was refused too: {err}"
    assert body["key"] == next_key, (
        f"the refused create consumed a number: the next card got {body['key']}, "
        f"not the {next_key} it was owed"
    )


def test_a_create_with_well_shaped_columns_still_lands(played, call) -> None:
    """The guard refuses shapes, not the encoding docs/06 chose.

    A create typed with one `id|text`, one `cmd` and one `path` is the ask every
    producer of this board makes, so a guard that refused it would be a worse bug
    than the one it fixes. The columns are read back through the door's
    `get_card_raw`, so the claim is about the stored text, not about what the
    verb echoed.
    """

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a card born with a declared gate",
            "--label",
            "shape",
            "--acceptance",
            "a1|an acceptance|uv run pytest -q",
            "--verification",
            "uv run pytest -q",
            "--pointer",
            "docs/06-mcp-api.md",
        ]
    )
    assert code == 0, f"a well-shaped create was refused: {err}"
    row = _raw(str(played["tokens"]["kaban"]), str(body["key"]))
    assert row["labels"] == ["shape"], row["labels"]
    assert row["acceptance"] == [
        {"id": "a1", "text": "an acceptance", "verify": "uv run pytest -q"}
    ], row["acceptance"]
    assert row["verification"] == [{"cmd": "uv run pytest -q"}], row["verification"]
    assert row["context_pointers"] == [{"path": "docs/06-mcp-api.md"}], row["context_pointers"]
