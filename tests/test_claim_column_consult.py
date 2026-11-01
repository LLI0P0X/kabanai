"""KBN-58: a claim that consults the flags column answers MALFORMED_COLUMN, not a crash.

`attempts.service.claim` reads the `flags` of the card the caller named to ask its
`needs_human` question, and until this card that read was a bare `json.loads`: a
**single-card consult**, the shape docs/06 settled on 2026-11-01 (KBN-49) for
`flag_card` and the `done` gate, sitting outside the closed set of asks the
06-conventions section states. Over stored text that will not parse it raised
`JSONDecodeError` out of the service — at the terminal an exit with no refusal
body, at the MCP door a tool call with no body at all (`structured_content`
null, `is_error` true): the one answer these docs forbid everywhere.

docs/06 was amended first (legitimacy 3, authorized by the board owner when this
card was filed): the `claim_task` row now names the consult and the code, and
the reach sentence joins the claim to the set, which is what makes an ask
outside it unable to infer its way in. The fix is to call the guard that landed
under KBN-46/49/50: `cards.columns.parse_column("flags", card.flags,
card_key=card.key)`.

What this file pins:

* **the refusal is named and carries the pair** — `MALFORMED_COLUMN` with
  `details.card` (the key the caller typed, never the internal id) and
  `details.column`, no traceback at either door;
* **it answers whoever named the card, human (level `None`) or agent** — the
  parse runs before the claim reads the caller's kind, so llipox at the
  terminal, llipox's token at the door and a level-2 agent's token at the door
  all answer the same body. That is deliberate: the board could not read the
  row either way, and the ask class — or the caller's — changes nothing;
* **both doors answer alike** — the terminal body and the door body for one
  damaged card are compared **to each other**, the equal pair being the
  evidence that one service call answers both and no transport holds a parse;
* **a refused claim writes nothing** — no attempt row (empty `attempt history`
  for that card), no lease (`attempt current` answers `{"lease": null}`), no
  `card.moved` or `attempt.started` row (the project feed is byte-identical),
  and the card keeps its stage (read through `card show --payload`, a view
  that parses no `flags`). The `updated_at` stamp is pinned by that feed
  read too: docs/09 promises every mutation commits the row change, the event
  insert and the bump together, so a feed that gained no row is the board's
  own statement that nothing bumped. Every read-back goes through the board's
  verbs — `attempt history`, `attempt current`, `events show`, `card show` —
  never through the database;
* **the damaged text stays stored** — after the refusal, `get_card_raw` still
  answers the same pair, so no partial write replaced it, and this build has
  no door-side repair for `flags` anyway (KBN-49, pinned in
  `tests/test_column_consult_guard.py`);
* **the guard refuses damaged text, not the claim itself** — a well-formed
  `needs_human` card still answers the agent `ILLEGAL_MOVE {flag: needs_human}`
  and still lets the human claim it, so the parse did not replace the guard it
  sits inside.

Damage is planted as stored bytes the way `tests/test_scan_column_shape.py` and
`tests/test_column_consult_guard.py` plant it — one named `sa.text` statement
per column, never composed — and it is always **unparseable** text: a
well-formed value of the wrong JSON kind is KBN-56's question, not this card's.
`_open_infra_fix` and the `verification_results` reads stay untouched (KBN-59,
KBN-60).

Both doors run through one board: the CLI caller the `call` fixture binds, and
an MCP door of its own per call (the wiring `tests/test_list_column_shape.py`
set). Everything here is synchronous for the same reason: the CLI verbs run
their own event loop, so the door calls are wrapped, not awaited.
"""

import asyncio
import json
from typing import Any

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: One statement per column, named by column, exactly as the earlier damage files
#: write it: the guard must be proven against the store, not against a mocked row.
_DAMAGE = sa.text("update cards set flags = :value where id = :card")

#: Unparseable text, never a wrong-but-valid JSON kind (KBN-56 owns that): an
#: unquoted key inside braces parses as neither JSON nor prose, which is the
#: whole of the damage a consult has to answer.
_BAD_TEXT = "{needs_human: true"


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
    assert answer.structured_content is not None, (
        f"the door answered `{tool}` with no body at all: is_error={answer.is_error}"
    )
    return dict(answer.structured_content)


def _call(token: str, tool: str, arguments: dict) -> dict:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it.

    Parsing is the assertion: a `JSONDecodeError` out of the claim path is not a
    refusal body, so the call that let one out fails here instead of quietly
    comparing nothing.
    """

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over an unparseable column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _raw(token: str, key: str) -> dict:
    """The exact row, read back before it is damaged: the guard needs the id."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


def _poison(card_id: str) -> None:
    """Write unparseable text into one card's `flags`, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE, {"value": _BAD_TEXT, "card": card_id})

    asyncio.run(write())


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str) -> str:
    """One more card, created the way a human creates one: the terminal."""

    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before it joins the ready queue (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _stage(call, key: str) -> str:
    """The stage of a card whose compact `card show` refuses, read off the payload's
    own first line (`CARD <key> [<stage>] …`, docs/04) instead of the database: the
    payload view parses `context_pointers`, `acceptance` and `verification`, never
    `flags`, which is what makes it the read to ask about this card."""

    code, body, err = call(["card", "show", key, "--payload"])
    assert code == 0, f"the payload view refused a column it never renders: {err}"
    first = str(body["payload"]).splitlines()[0]
    assert first.startswith(f"CARD {key} ["), f"the payload does not open with the card: {first}"
    return first.split("[", 1)[1].split("]", 1)[0]


def _attempts_for(call, key: str) -> Any:
    """Every attempt row this board can name for one card: the terminal's `attempt
    history`, which is the door's `get_attempts` rows (docs/06)."""

    code, rows, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the board refused its own history: {err}"
    return rows


def test_a_claim_over_an_unreadable_flags_column_refuses_by_name_at_both_doors(
    played, call
) -> None:
    """Acceptance `A1`: the consult answers the code, and the refused claim writes
    nothing.

    One `ready` card, its `flags` holding text that will not parse. The claim
    reaches that column through its `needs_human` guard, before the first claim
    row is written, and before it learns who is asking — so the same refusal
    answers llipox at the terminal (a human, level `None`), llipox's token at
    the MCP door, and a level-2 agent's token at the door. Bodies are compared
    to **each other**: one service call, one parse, one answer.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "claimbot", 2)
    key = _card(call, "a ready card whose flags will not parse")
    _to_ready(call, key)
    _poison(str(_raw(human, key)["id"]))
    feed = _feed(call)

    # The human at the terminal: refused by name, with the pair, and no payload.
    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code != 0, f"the claim answered over an unreadable column: {body}"
    assert body == {}, f"a refused claim answered a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the claim answered the damage without a name: {at_terminal}"
    )
    assert at_terminal["details"] == {"card": key, "column": "flags"}, (
        f"the refusal did not name the card and the column: {at_terminal}"
    )

    # The same ask at the MCP door — human token first: whoever named the card,
    # level `None` included, answers this code.
    at_door_human = _door_error(_call(human, "claim_task", {"card_key": key}))
    assert at_door_human == at_terminal, (
        f"the two doors answered one damaged column differently:\n{at_door_human}\n{at_terminal}"
    )

    # And the agent at the door: same body, because the consult refuses before
    # the claim reads the caller's kind.
    at_door_bot = _door_error(_call(bot, "claim_task", {"card_key": key}))
    assert at_door_bot == at_terminal, (
        f"the claim answered human and agent differently:\n{at_door_bot}\n{at_terminal}"
    )

    # The refused claim wrote nothing, read back through the board's own verbs.
    # No attempt row exists for this card at all...
    assert _attempts_for(call, key) == [], f"a refused claim wrote an attempt row: {key}"
    # ... so no lease either...
    code, lease, err = call(["attempt", "current", "--project", "kaban", "--actor", "claimbot"])
    assert code == 0 and lease == {"lease": None}, f"a refused claim left a lease: {lease} {err}"
    # ... the card keeps the stage it stood in...
    assert _stage(call, key) == "ready", f"the refused claim moved the card: {key}"
    # ... and the feed gained no row: no `card.moved`, no `attempt.started`, and —
    # since docs/09 commits every row change, event insert and `updated_at` bump
    # as one transaction — no bump either.
    assert _feed(call) == feed, "a refused claim touched the feed"
    # The damaged text is still the text that is stored: the raw read still
    # answers the same pair, so no partial write replaced it either.
    raw_after = _door_error(_call(human, "get_card_raw", {"card_key": key}))
    assert raw_after["code"] == "MALFORMED_COLUMN", raw_after
    assert raw_after["details"] == {"card": key, "column": "flags"}, raw_after


def test_the_guard_refuses_damaged_text_and_not_the_claim_itself(played, call) -> None:
    """The other direction, without which the refusal above proves nothing: an ask
    that refused every claim would pass it too.

    A `ready` card with `needs_human` set the legal way (through the door's own
    `flag_card`, over a column that parses) still answers the agent
    `ILLEGAL_MOVE` naming the flag — the parse hands the guard a dict, the guard
    still guards — and still lets the human claim it, writing the attempt, the
    lease, the `card.moved` row and `in_progress`. A card nobody flagged is
    claimed by the agent at the door like always.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "waitbot", 2)
    waiting = _card(call, "a human-waiting card the board can read")
    _to_ready(call, waiting)
    answer = _call(human, "flag_card", {"card_key": waiting, "set": {"needs_human": True}})
    assert "error" not in answer, f"the board refused to set the flag: {answer}"

    refused = _door_error(_call(bot, "claim_task", {"card_key": waiting}))
    assert refused["code"] == "ILLEGAL_MOVE", (
        f"a well-formed needs_human card stopped answering the agent: {refused}"
    )
    assert refused["details"] == {"flag": "needs_human"}, refused

    code, body, err = call(["attempt", "claim", waiting, "--actor", "llipox"])
    assert code == 0, f"a human was refused over a column the board can read: {err}"
    assert str(body["key"]) == waiting and body["stage"] == "in_progress", body

    free = _card(call, "a plain ready card")
    _to_ready(call, free)
    claimed = _call(bot, "claim_task", {"card_key": free})
    assert "error" not in claimed, f"the door refused a well-formed claim: {claimed}"
    assert str(claimed["key"]) == free and claimed["stage"] == "in_progress", claimed
