"""KBN-71: an ask that names no key is refused at the one writer, and nothing lands.

`cards.service.flag` takes `set` and `clear` and never asked whether either
named a key: with neither, it parsed the column, popped nothing, updated
nothing, wrote the same JSON text back, published `card.flagged` with an
empty `set` and `clear`, and bumped `cards.updated_at` — a false success and
a false audit row (docs/06 `flag_card`, measured on a temp board at the
terminal KBN-55 gave). The docs row landed first (docs/06, the commit before
this one's code): the ask is `MALFORMED_ARGUMENT`, the flag side of the empty
edit the `update_card` case already refuses — an ask that named nothing to
change changes nothing, and the feed is the record of what changed.

One test per acceptance item this file verifies, plus the ordering walk the
review's first finding owed inside `empty-ask-refused`:

* **empty-ask-refused** — the ask typed at the terminal with neither `--set`
  nor `--clear`, and the door's same ask with the arguments omitted and with
  them explicitly empty, are refused with **one body**: `MALFORMED_ARGUMENT`,
  `details` the ask as received (normalized, so an omitted argument and an
  empty one answer alike) and `legal` the ask's key vocabulary — read here out
  of the board's own unknown-key refusal of the same call, never out of a list
  written in this file. And nothing lands, read through the board's own reads:
  the row the door's `get_card_raw` answers carries the parsed column **and**
  the stamp, and `write_fields` writes the column and the stamp in one UPDATE
  (cards/repo.py), so an unchanged row is the proof no column write ran; the
  `events show` feed carries the copy of every fact, so its equality is the
  proof no `card.flagged` row was published;
* **empty-ask-refused, the ordering clause** — on a card whose `flags` column
  does not parse, the empty ask answers `MALFORMED_ARGUMENT` and the named
  ask on the same column keeps `MALFORMED_COLUMN`: the empty ask reads no
  board state, so the parse guard never runs for it, and the docs row now
  says so in one sentence (docs/06 `flag_card`). The damage is planted as
  stored text past every verb of this board, the way
  `tests/test_column_consult_guard.py` sets; both refusals are walked at both
  doors, and neither leaves a feed row or writes over the damage;
* **one-guard-at-the-service** — the refusal lives in `cards.service.flag`:
  the structural half reads the three trees (the KBN-69 precedent), because
  equal bodies alone cannot locate a guard — two door-side checks could answer
  alike — so `flag()` is read to hold the `reject(MALFORMED_ARGUMENT, ...)`
  and both transport functions are read to hold no `reject` and no `raise` at
  all; the behavioural half walks the same one-body comparison the first test
  pins, for this item's "both doors answer alike" clause.

The walk stays end-to-end: every ask is written through a verb (the terminal
and the door's `flag_card` over the wire) and every board read goes back
through a verb (`card show`'s sibling reads, the `events show` feed, the
door's `get_card_raw`), scoped to one project. The terminal holds no rule of
its own and was not touched, so the refusal reaches it as the service's body
on stderr, exit 1, with no stdout body.

What this file deliberately does not pin: the asks that name at least one key
(`tests/test_card_flag_verb.py` is that contract and stays green with no
assertion weakened), the `blocked_by`-only ask routing to the link writer
(`tests/test_unlink_card.py` pins the write that routing lands), the
`ILLEGAL_MOVE` refusals the guard leaves exactly as they were (unknown key,
bad `risk`, non-boolean, agent clearing `needs_human` — walked by KBN-55's
file), and the docs row itself (the `docs-name-the-code` item is the docs
commit that lands before the code, checked by the diff, not by a test).
"""

import ast
import asyncio
import json
from pathlib import Path

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REPO_ROOT = Path(__file__).resolve().parents[1]
CARDS_SERVICE = REPO_ROOT / "backend" / "kabanai" / "modules" / "cards" / "service.py"
CLI = REPO_ROOT / "backend" / "kabanai" / "cli.py"
MCP_TOOLS = REPO_ROOT / "backend" / "kabanai" / "mcp" / "tools.py"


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


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


#: Damage written straight at the column, past every verb of this board (the
#: precedent `tests/test_column_consult_guard.py` set): a bare word parses as
#: neither the JSON docs/03 declares for `flags` nor anything else, and
#: parsing as neither is the whole of the damage.
_DAMAGE_FLAGS = sa.text("update cards set flags = :value where id = :card")


def _poison_flags(card_id: str) -> None:
    """Write damaged text into the card's `flags`, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE_FLAGS, {"value": "needs_human", "card": card_id})

    asyncio.run(write())


def _function(path: Path, name: str) -> ast.AsyncFunctionDef:
    """One top-level async function of a module, read from its source."""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{path.name} declares no async function {name}")  # pragma: no cover


def _reject_calls(func: ast.AST, code_name: str | None = None) -> list[ast.Call]:
    """Every `reject(...)` call inside a function, optionally one code's."""

    found = []
    for node in ast.walk(func):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        if node.func.id != "reject":
            continue
        if code_name is not None and not (
            node.args and isinstance(node.args[0], ast.Name) and node.args[0].id == code_name
        ):
            continue
        found.append(node)
    return found


def test_an_ask_naming_no_key_is_refused_at_both_doors_and_nothing_lands(played, call) -> None:
    """Acceptance `empty-ask-refused`: one body at both doors, and nothing lands.

    The column holds a value before the empty ask — a named ask raises `risk`
    first — so "writes the same text back" is the write the row could show,
    and the row and the feed are read through the board's own verbs before and
    after. The vocabulary the refusal offers is read out of the board's own
    unknown-key answer, never written here.
    """

    human = str(played["tokens"]["kaban"])

    code, _prior, err = call(["card", "flag", "KBN-1", "--actor", "llipox", "--set", "risk=low"])
    assert code == 0, f"the board refused the named ask the empty ask follows: {err}"
    before_row = _raw(human, "KBN-1")
    before_feed = _feed(call)

    # The terminal: the ask KBN-55 gave a human, typed with neither flag.
    code, body, err = call(["card", "flag", "KBN-1", "--actor", "llipox"])
    assert code == 1, f"the terminal answered success for an ask that named nothing: {body}"
    assert body == {}, f"the refusal printed a body on stdout: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_ARGUMENT", (
        f"the empty ask answered another code: {at_terminal}"
    )

    # The ask's vocabulary, out of the board's own answer: the unknown-key
    # refusal of the same call names the keys the ask can carry, `blocked_by`
    # included, and the empty ask offers exactly that list.
    code, _body, err = call(["card", "flag", "KBN-1", "--actor", "llipox", "--set", "colour=blue"])
    assert code == 1, "the board accepted an unknown key: it would not name the vocabulary"
    vocabulary = json.loads(err)["error"]["legal"]
    assert at_terminal["legal"] == vocabulary, (
        f"the refusal does not name the ask's own vocabulary: {at_terminal['legal']}"
    )

    # The rejected value: the ask as received — nothing in either slot.
    assert at_terminal["details"] == {"set": {}, "clear": []}, (
        f"the refusal does not carry the ask it rejected: {at_terminal}"
    )

    # The door answers the same body for the same ask — with the arguments
    # omitted and with them explicitly empty alike, because the ask is read
    # where it is read: at the one service call.
    for arguments in (
        {"card_key": "KBN-1"},
        {"card_key": "KBN-1", "set": {}, "clear": []},
    ):
        at_door = _door_error(_call(human, "flag_card", arguments))
        assert at_door == at_terminal, (
            f"the two doors refused one ask differently: door={at_door} terminal={at_terminal}"
        )

    # Nothing landed: the row — the parsed column and the stamp — and the feed
    # are what they were.
    assert _raw(human, "KBN-1") == before_row, (
        "a refused empty ask changed the row: the column or the stamp moved"
    )
    assert _feed(call) == before_feed, "a refused empty ask touched the feed"


def test_the_guard_lives_in_the_service_and_neither_transport_holds_a_check(played, call) -> None:
    """Acceptance `one-guard-at-the-service`: the refusal is the service's body.

    Equal bodies alone cannot locate a guard — two door-side checks could
    answer alike — so the structural half reads the trees: `flag()` holds the
    `reject(MALFORMED_ARGUMENT, ...)`, and neither transport function holds a
    `reject` or a `raise` of its own, the second guard for one column the
    docs/06 `flag_card` row refuses. The behavioural half walks the one-body
    comparison for this item's "both doors answer alike" clause.
    """

    guard = _reject_calls(_function(CARDS_SERVICE, "flag"), "MALFORMED_ARGUMENT")
    assert guard, (
        "cards.service.flag holds no MALFORMED_ARGUMENT reject: the guard is not "
        "where docs/06 names it"
    )
    for path, name in ((CLI, "_card_flag"), (MCP_TOOLS, "flag_card")):
        func = _function(path, name)
        assert _reject_calls(func) == [], (
            f"{name} holds a reject of its own: a second guard for one column"
        )
        assert [node for node in ast.walk(func) if isinstance(node, ast.Raise)] == [], (
            f"{name} raises of its own: a second guard for one column"
        )

    human = str(played["tokens"]["kaban"])
    code, _body, err = call(["card", "flag", "KBN-1", "--actor", "llipox"])
    assert code == 1, f"the terminal answered success for an ask that named nothing: {_body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(_call(human, "flag_card", {"card_key": "KBN-1"}))
    assert at_terminal == at_door, (
        f"the two doors refused one ask differently: door={at_door} terminal={at_terminal}"
    )


def test_on_a_damaged_column_the_empty_ask_answers_before_the_parse_guard(played, call) -> None:
    """Acceptance `empty-ask-refused`, the ordering clause the review named.

    docs/06 `flag_card` now states which refusal answers when one card could
    trigger both: the empty ask first, because it reads no board state — the
    argument is refused where it is read — so the damaged column is never
    consulted for an ask that named nothing, while a named ask on the same
    column keeps the `MALFORMED_COLUMN` answer the row states first. The
    damage is planted as stored text past every verb of this board, the way
    `tests/test_column_consult_guard.py` sets, and both refusals are walked
    at both doors: equal bodies, no feed row, and the damaged text still
    stored — a refusal that had written would have replaced it with parsable
    JSON, and the compact read would have answered.
    """

    human = str(played["tokens"]["kaban"])
    card_id = str(_raw(human, "KBN-1")["id"])
    _poison_flags(card_id)
    feed = _feed(call)

    # The empty ask on the damaged column: the refusal that reads no board
    # state answers, at both doors, with one body.
    code, _body, err = call(["card", "flag", "KBN-1", "--actor", "llipox"])
    assert code == 1, f"the terminal answered success for an ask that named nothing: {_body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_ARGUMENT", (
        f"the empty ask answered the parse guard instead of its own refusal: {at_terminal}"
    )
    at_door = _door_error(_call(human, "flag_card", {"card_key": "KBN-1"}))
    assert at_door == at_terminal, (
        f"the two doors refused the empty ask on the damage differently: "
        f"door={at_door} terminal={at_terminal}"
    )

    # The named ask on the SAME damaged column keeps the parse answer, at both
    # doors: it reaches the column read, and the column refuses it.
    code, _body, err = call(["card", "flag", "KBN-1", "--actor", "llipox", "--set", "risk=low"])
    assert code == 1, f"the terminal wrote over a column the board could not read: {_body}"
    named = _terminal_error(err)
    assert named["code"] == "MALFORMED_COLUMN", f"the named ask answered another code: {named}"
    assert named["details"] == {"card": "KBN-1", "column": "flags"}, (
        f"the refusal does not name the card and the column: {named}"
    )
    named_door = _door_error(
        _call(human, "flag_card", {"card_key": "KBN-1", "set": {"risk": "low"}})
    )
    assert named_door == named, (
        f"the two doors refused the named ask on the damage differently: "
        f"door={named_door} terminal={named}"
    )

    # Neither refusal landed: the feed carries no row, and the damaged text is
    # still the stored text.
    assert _feed(call) == feed, "a refused flag ask touched the feed"
    still = _terminal_error(call(["card", "show", "KBN-1"])[2])
    assert still["code"] == "MALFORMED_COLUMN", f"the damage was written over: {still}"