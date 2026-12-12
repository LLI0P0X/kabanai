"""KBN-55: the terminal has a flag verb, and the verb holds no rule of its own.

docs/02 routes `needs_human` to a person and the terminal is that person's
door, but the only write door for flags was the MCP tool: a human sitting at
the terminal could not clear the escalation signal the board raised on an
agent's behalf, could not set `risk`, could not set or clear `suggest_split`,
while `card list --flag` could filter by flags the same terminal could not
set and `card update` refused the column with a message naming `flag` as the
route — a route the caller standing at that terminal did not have. The verb
is `kabanai card flag <key> --actor <name>` with repeatable `--set
NAME=VALUE` and `--clear NAME`, the grammar docs/04 *Flags* names (the docs
commit lands before the code). What this file pins, one acceptance item per
test:

* **human-clears-needs-human** — a human clears the signal at the terminal,
  the stored column loses the key at both widths of the board's own read, and
  `card list --flag needs_human` answers without the card;
* **agent-may-not-silence** — an agent asking the same is refused with the
  service's `ILLEGAL_MOVE` body naming the clearable keys — read out of the
  board's own flag vocabulary, never out of a list written here — and nothing
  lands: no column, no `card.flagged` row, no `updated_at` bump;
* **no-door-rule-of-its-own** — an unknown key, a non-boolean, a bad `risk`
  and a damaged column answer `cards.service.flag` verbatim at the terminal,
  each compared to the door's body for the same ask; the entry with no `=` is
  grammar, answered by argparse with exit 2, never by a code of docs/06;
* **both-doors-answer-alike** — one ask answered at both doors gives the same
  body, success and refusal alike, because both call the one service function.

The terminal converts spelling only — `true`/`false` become booleans, every
other value travels as text — and holds no key list, no level check, no parse
of the column and no refusal of its own: every wrong ask is the service's
body at the door a human types at. `blocked_by` is no exception: the service
routes it to the link writer, and this verb travels it unchanged.

The damage is planted as **stored text**, one `sa.text` statement, inside the
fixture's own transaction — the precedent `tests/test_column_consult_guard.py`
set. A test that drives the CLI stays synchronous: the CLI runs its own event
loop, so the wire work is reached through `asyncio.run` around a helper (the
wiring `tests/test_card_update_cli.py` documents). Every board read goes
through a board verb — `card show`, `card list`, the `events show` feed, and
the door's `get_card_raw` — and every query is scoped to one project.
"""

import asyncio
import json

import httpx2
import pytest
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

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


def test_a_human_clears_needs_human_and_the_queue_answers_without_it(played, call) -> None:
    """Acceptance `human-clears-needs-human`: the signal a person raised, a person lifts.

    `needs_human` is the state docs/02 routes to a person and the terminal is
    that person's door, so the walk runs through it: an agent raises the signal
    with `--set needs_human=true` — setting is open at every level (06-tools
    `flag_card`: 1 to set) — the filtered queue answers the card, a human
    clears it with `--clear needs_human`, the stored column loses the key and
    the same filter answers without the card. The column is read back through
    the board's own reads at both widths: the door's `get_card_raw` and the
    terminal's compact `card show`, which parses `flags` itself.
    """

    human = str(played["tokens"]["kaban"])
    _agent(call, "flag-raiser", 1)

    code, body, err = call(
        ["card", "flag", "KBN-1", "--actor", "flag-raiser", "--set", "needs_human=true"]
    )
    assert code == 0, f"the terminal refused the flag write: {err}"
    assert body["key"] == "KBN-1", f"the answer names another card: {body}"
    assert body["flags"]["needs_human"] is True, (
        f"the spelling did not convert to a boolean: {body}"
    )

    code, rows, err = call(["card", "list", "--project", "kaban", "--flag", "needs_human"])
    assert code == 0, f"the board refused its own filter: {err}"
    assert "KBN-1" in [row["key"] for row in rows], (
        f"the raised signal did not reach the queue that reads it: {rows}"
    )

    code, body, err = call(["card", "flag", "KBN-1", "--actor", "llipox", "--clear", "needs_human"])
    assert code == 0, f"the terminal refused the human's clear: {err}"
    assert "needs_human" not in body["flags"], f"the clear left the key: {body}"

    raw = _raw(human, "KBN-1")
    assert "needs_human" not in raw["flags"], f"the stored column kept the key: {raw['flags']}"
    code, shown, err = call(["card", "show", "KBN-1"])
    assert code == 0, f"the terminal could not read its own clear back: {err}"
    assert "needs_human" not in shown["flags"], f"the compact projection kept the key: {shown}"

    code, rows, err = call(["card", "list", "--project", "kaban", "--flag", "needs_human"])
    assert code == 0, f"the board refused the filter after the clear: {err}"
    assert "KBN-1" not in [row["key"] for row in rows], (
        f"the cleared card still answers the filter: {rows}"
    )


def test_an_agent_may_not_silence_the_escalation_and_nothing_lands(played, call) -> None:
    """Acceptance `agent-may-not-silence`: the refusal is the service's, and nothing lands.

    The guard lives in `cards.service.flag`: an agent asking the same clear is
    refused `ILLEGAL_MOVE` naming the keys that stay clearable — read here out
    of the board's own vocabulary (the `UNKNOWN_FLAG` refusal of a filter
    naming a non-flag), never out of a list written in this file. The refusal
    body is the door's body for the same ask, and nothing of it lands: no
    column write, no `card.flagged` row and no `updated_at` bump, each read
    through the board's own reads before and after.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "flag-queller", 2)
    code, _body, err = call(
        ["card", "flag", "KBN-1", "--actor", "llipox", "--set", "needs_human=true"]
    )
    assert code == 0, f"the human could not raise the signal: {err}"
    before_row = _raw(human, "KBN-1")
    before_feed = _feed(call)

    code, body, err = call(
        ["card", "flag", "KBN-1", "--actor", "flag-queller", "--clear", "needs_human"]
    )
    assert code == 1, f"the terminal let an agent silence the escalation: {body}"
    assert body == {}, f"the refusal printed a body on stdout: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        _call(worker, "flag_card", {"card_key": "KBN-1", "clear": ["needs_human"]})
    )
    assert at_terminal == at_door, (
        f"the two doors refused one call differently: door={at_door} terminal={at_terminal}"
    )
    assert at_terminal["code"] == "ILLEGAL_MOVE", (
        f"the guard answered another code: {at_terminal}"
    )

    # The clearable keys, named by the board's own vocabulary: the filter
    # refusal of a non-flag lists the closed flag set, and the clearable set is
    # that set minus the one key an agent may not clear.
    code, _rows, err = call(["card", "list", "--project", "kaban", "--flag", "blocked_by"])
    assert code == 1, "the board accepted a non-flag filter: it would not name the set"
    vocabulary = json.loads(err)["error"]["details"]["known"]
    assert "needs_human" in vocabulary, f"the vocabulary does not name the flag: {vocabulary}"
    assert set(at_terminal["legal"]) == set(vocabulary) - {"needs_human"}, (
        f"the refusal does not name exactly the clearable keys: {at_terminal['legal']}"
    )
    assert "needs_human" not in at_terminal["legal"], (
        f"the refusal offered the key it refused: {at_terminal}"
    )

    # Nothing landed: the row — column and stamp — and the feed are what they were.
    assert _raw(human, "KBN-1") == before_row, "a refused clear changed the row"
    assert _feed(call) == before_feed, "a refused clear touched the feed"


def test_the_verb_holds_no_rule_and_the_service_answers_verbatim(played, call) -> None:
    """Acceptance `no-door-rule-of-its-own`: every wrong ask is the service's body.

    An unknown key, a non-boolean for a boolean flag, a `risk` outside the
    three levels and a damaged `flags` column are all refused by
    `cards.service.flag`, and this verb converts spelling, builds the argument
    and nothing else — so each ask is answered at the terminal with the body
    the MCP door answers for the same ask by the same actor, compared to each
    other here rather than to literals. The fifth answer is grammar, not rule:
    an entry with no `=` is not an ask the service can receive, and argparse
    answers it with usage text and exit 2 — the answer `card next` gives for a
    missing `--project` — never a code of docs/06.
    """

    human = str(played["tokens"]["kaban"])

    def both(ask: list[str], tool_set: dict) -> dict:
        """One wrong ask at both doors, by one actor: the terminal refusal, equal to the door's."""

        code, _body, err = call(ask)
        assert code == 1, f"the terminal accepted the wrong ask: {ask}"
        at_terminal = _terminal_error(err)
        at_door = _door_error(
            _call(human, "flag_card", {"card_key": "KBN-1", "set": tool_set})
        )
        assert at_terminal == at_door, (
            f"the two doors refused one ask differently: "
            f"door={at_door} terminal={at_terminal}"
        )
        return at_terminal

    # (a) an unknown key: the service names the legal vocabulary, `blocked_by`
    #     included, because it names a card and is stored as a link.
    unknown = both(
        ["card", "flag", "KBN-1", "--actor", "llipox", "--set", "colour=blue"],
        {"colour": "blue"},
    )
    assert unknown["code"] == "ILLEGAL_MOVE", f"the unknown key answered another code: {unknown}"
    assert "colour" in unknown["message"], f"the refusal does not name the bad key: {unknown}"

    # (b) a non-boolean for a boolean flag: `maybe` is not a spelling the
    #     terminal converts, so it travels as text and the service refuses it.
    non_boolean = both(
        ["card", "flag", "KBN-1", "--actor", "llipox", "--set", "needs_human=maybe"],
        {"needs_human": "maybe"},
    )
    assert "boolean" in non_boolean["message"], (
        f"the refusal is not about the kind: {non_boolean}"
    )

    # (c) a bad risk: the three levels are the service's vocabulary.
    bad_risk = both(
        ["card", "flag", "KBN-1", "--actor", "llipox", "--set", "risk=extreme"],
        {"risk": "extreme"},
    )
    assert "risk" in bad_risk["message"].lower(), (
        f"the refusal is not about the risk: {bad_risk}"
    )

    # (d) a damaged column: the verb reads nothing of its own, so the guard the
    #     service holds for the read-modify-write answers here too, naming the
    #     card and the column, and writes nothing.
    card_id = str(_raw(human, "KBN-1")["id"])
    _poison_flags(card_id)
    feed = _feed(call)
    code, _body, err = call(["card", "flag", "KBN-1", "--actor", "llipox", "--set", "risk=low"])
    assert code == 1, "the terminal wrote over a column the board could not read"
    damaged = _terminal_error(err)
    at_door = _door_error(
        _call(human, "flag_card", {"card_key": "KBN-1", "set": {"risk": "low"}})
    )
    assert damaged == at_door, f"the doors refused the damage differently: {at_door} {damaged}"
    assert damaged["code"] == "MALFORMED_COLUMN", (
        f"the damage answered another code: {damaged}"
    )
    assert damaged["details"] == {"card": "KBN-1", "column": "flags"}, (
        f"the refusal does not name the card and the column: {damaged}"
    )
    assert _feed(call) == feed, "the refused flag touched the feed"
    # The damaged text is still the stored text: a write would have replaced it
    # with parsable JSON, and the compact projection would have answered.
    still = _terminal_error(call(["card", "show", "KBN-1"])[2])
    assert still["code"] == "MALFORMED_COLUMN", f"the damage was written over: {still}"

    # (e) the grammar half: no `=`, no ask — argparse, not a code.
    with pytest.raises(SystemExit) as stop:
        call(["card", "flag", "KBN-1", "--actor", "llipox", "--set", "needs_human"])
    assert stop.value.code == 2, f"the grammar error was not answered by argparse: {stop.value}"


def test_one_ask_answers_one_body_at_both_doors(played, call) -> None:
    """Acceptance `both-doors-answer-alike`: one service function, one body.

    The success body and the refusal body are each compared to each other,
    never to a literal: the terminal answer and the door answer for the same
    ask by the same actor are equal, which is the evidence that both doors
    call the one service function and neither builds a body of its own. The
    column the success body claims is the column stored, read back through
    the door's raw view.

    The success ask leaves a flag already on the card in place — a second flag
    is raised first, then `risk` is asked — so the two bodies cannot coincide
    by accident: a body built from what the caller typed would carry only
    `risk`, while the row the service returned carries both. That is the
    review's mutation proof (FINDING 1) — the ask-derived body
    `{"flags": dict(args.set or [])}` left this test green while the one
    success ask named the only flag on the card, and the prior flag is what
    makes the comparison pin the body to the row, not to the ask.
    """

    worker = _agent(call, "flag-alike", 2)

    # Raise a second flag first, so the success ask below leaves a flag already
    # on the card in place and an ask-derived body cannot coincide with the row's.
    code, _prior, err = call(
        ["card", "flag", "KBN-1", "--actor", "flag-alike", "--set", "suggest_split=true"]
    )
    assert code == 0, f"the board refused the prior flag the check depends on: {err}"

    code, terminal, err = call(
        ["card", "flag", "KBN-1", "--actor", "flag-alike", "--set", "risk=high"]
    )
    assert code == 0, f"the terminal refused its own flag write: {err}"
    at_door = _call(worker, "flag_card", {"card_key": "KBN-1", "set": {"risk": "high"}})
    assert "error" not in at_door, f"the door refused the same ask: {at_door}"
    assert terminal == at_door, (
        "the terminal and the door do not answer one ask alike, so they are not "
        f"one write path: door={at_door} terminal={terminal}"
    )
    assert terminal["key"] == "KBN-1", f"the answer names another card: {terminal}"
    assert _raw(worker, "KBN-1")["flags"] == terminal["flags"], (
        f"the body does not describe the stored column: {terminal}"
    )

    # The refusal half: the one ask an agent may not make — the human-only
    # clearing of `needs_human` — refused the same way at both doors.
    code, _body, err = call(
        ["card", "flag", "KBN-1", "--actor", "flag-alike", "--clear", "needs_human"]
    )
    assert code == 1, f"the terminal let the agent clear needs_human: {_body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        _call(worker, "flag_card", {"card_key": "KBN-1", "clear": ["needs_human"]})
    )
    assert at_terminal == at_door, (
        f"the two doors refused one call differently: door={at_door} terminal={at_terminal}"
    )