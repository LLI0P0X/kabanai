"""KBN-51: a required value that is the empty string is refused at the write.

`require_list_shape` checks that a rendered key is present, not that its value
has any content. The terminal builds `--verification '|note'` into
`{"cmd": ""}` (a leading empty field is an empty string, not an absent key),
and `update_card` accepts the same JSON text, so an empty declared command
lands. What that costs: `declared_commands` returns every declared `cmd`
including the empty one, while the `review_queue` entry gate builds its
`reported` map with `if item.get("cmd")` and drops an empty report. So the
empty declaration can never be reported ok, the card can never enter
`review_queue`, and the refusal it answers names `not_ok` with a bare empty
string the caller cannot act on or locate.

What this file pins:

* **`empty-required-refused`** — an empty value for a required key is refused
  at both doors with one body, naming the column, the item position and the
  key: at the update door (terminal and MCP, compared to each other) and at
  the create side, where the refusal also leaves the card number unconsumed;
* **`optional-may-stay-empty`** — an absent or empty optional value still
  lands, so the guard refuses emptiness only where a read would lose the
  item.

The third acceptance item, **`gate-keeps-its-guard`**, is answered without a
test in this file: the `review_queue` gate is left untouched and the whole
suite stays green, which is what the item asks ("no assertion there is
loosened"). A test that walked the gate over a planted empty declaration would
enshrine the refusal that state answers today — `ILLEGAL_MOVE` carrying
`details.not_ok` `[""]`, a bare empty string the caller cannot act on or
locate — the very answer this card's docs notes say must not stand, and no
test asserting a better refusal is writable without changing the gate the item
forbids touching. The planted row is therefore left unexercised, the docs
note's conditional stays open, and both stored-damage routes are measured and
recorded in the KBN-51 card comment instead of pinned here.

The walk is the proof: type the ask at the terminal that builds the empty
value, read the refusal back, and read the board to prove nothing landed —
no column write, no event, no `updated_at` bump, and the card number
unconsumed on the create side.
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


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


def test_empty_required_value_refuses_at_both_doors(played, call) -> None:
    """`empty-required-refused`: an empty value for a required key is refused.

    The terminal builds `--verification '|note'` into `{"cmd": "", "note": "note"}`
    (a leading empty field is an empty string, not an absent key), and the MCP
    door carries the same JSON text. Both doors refuse with one body naming the
    column, the item position and the key, so the caller knows which flag to
    retype.
    """

    human = str(played["tokens"]["kaban"])
    before = _raw(human, "KBN-1")
    feed = _feed(call)

    # Terminal: --verification '|note' builds an empty cmd
    typed = call(["card", "update", "KBN-1", "--actor", "llipox", "--verification", "|note"])
    assert typed[0] == 1, f"the terminal accepted an empty required value: {typed}"
    at_terminal = _terminal_error(typed[2])

    # Door: the same JSON text
    at_door = _door_error(
        _call(
            human,
            "update_card",
            {"card_key": "KBN-1", "fields": {"verification": '[{"cmd": "", "note": "note"}]'}},
        )
    )

    # Both doors answer the same body
    assert at_terminal == at_door, (
        f"the two doors refuse differently:\n{at_door}\n{at_terminal}"
    )
    assert at_door["code"] == "MALFORMED_ARGUMENT"
    assert at_door["details"]["field"] == "verification"
    assert at_door["details"]["index"] == 0
    assert at_door["details"]["key"] == "cmd"

    # Nothing landed: no column write, no event, no bump
    assert _raw(human, "KBN-1") == before, "a refused update moved the row"
    assert _feed(call) == feed, "a refused update touched the feed"


def test_empty_required_value_refuses_on_create(played, call) -> None:
    """`empty-required-refused` on the create side: the card number is unconsumed.

    A create carrying an empty required value is refused before the key is
    minted, so nothing is written and the card number is not consumed. The next
    accepted create gets the number this one did not earn.
    """

    before = _rows(call)
    feed = _feed(call)
    highest = max(int(str(row["key"]).rsplit("-", 1)[1]) for row in before)
    next_key = f"KBN-{highest + 1}"

    # Terminal: --acceptance '|text' builds an empty id
    refused = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a card born with an empty required value",
            "--acceptance",
            "|text",
        ]
    )
    assert refused[0] == 1, f"the create stored an empty required value: {refused[1]}"
    assert _terminal_error(refused[2])["code"] == "MALFORMED_ARGUMENT"

    # Nothing landed
    assert _rows(call) == before, f"a refused create wrote a row: {_rows(call)}"
    assert _feed(call) == feed, "a refused create reached the feed"

    # The next accepted create gets the number this one did not earn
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
            "--acceptance",
            "a1|an acceptance",
        ]
    )
    assert code == 0, f"the create after the refusal was refused too: {err}"
    assert body["key"] == next_key, (
        f"the refused create consumed a number: the next card got {body['key']}, "
        f"not the {next_key} it was owed"
    )


def test_optional_values_may_stay_empty(played, call) -> None:
    """`optional-may-stay-empty`: an absent or empty optional value still lands.

    The guard refuses emptiness only where a read would lose the item. Optional
    values (`verify`, `note`) stay allowed to be absent or empty, so the guard
    does not refuse them.
    """

    human = str(played["tokens"]["kaban"])

    # Empty note is allowed (optional)
    landed = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "llipox",
            "--verification",
            "uv run pytest -q|",
        ]
    )
    assert landed[0] == 0, f"the terminal refused an empty optional note: {landed[2]}"
    assert landed[1]["fields"] == ["verification"]

    row = _raw(human, "KBN-1")
    assert row["verification"] == [{"cmd": "uv run pytest -q", "note": ""}], row["verification"]

    # Empty verify is allowed (optional)
    landed = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "llipox",
            "--acceptance",
            "a1|an acceptance|",
        ]
    )
    assert landed[0] == 0, f"the terminal refused an empty optional verify: {landed[2]}"
    assert landed[1]["fields"] == ["acceptance"]

    row = _raw(human, "KBN-1")
    expected = [{"id": "a1", "text": "an acceptance", "verify": ""}]
    assert row["acceptance"] == expected, row["acceptance"]