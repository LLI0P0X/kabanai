"""KBN-10: a link is a row, so undoing one is a delete — and nothing else (docs/02, docs/03).

docs/03-notes and docs/02-rules name the same contract twice each: the un-doing is "a
delete through the cards service (`unlink_card`, 06-tools) that writes a `card.unlinked`
event", it "touches no other table", and "an agent may remove a `blocked_by` link it
created; removing one created by anyone else is a human act". So this file walks that
walk rather restating the rules: a real bearer writes a `blocked_by` link through the
door, the same bearer removes it, and the board is read back after the fact.

What the read-back proves, in the docs' own words:

* the row is gone and the card is pickable again — `get_card_raw`'s `links` answer empty
  and the agent payload's `BLOCKERS:` answers `none`, so the derived view every pick reads
  is what an undo changes;
* one `card.unlinked` row carries the link's `type`, its `reason` and the bearer's actor,
  and the card's `updated_at` moved with the delete — row change, event insert and bump in
  one transaction (docs/09) — while the write's own `card.linked` row survives: an undo
  erases a row, it does not erase the history that says the row existed;
* nothing else moved at all: the target card's whole row, both cards' stage, flags, labels
  and attempt rows are identical across the undo, so "touches no other table" is checked
  against the board rather than of the code. The `env` failure class writes a `blocked_by`
  link nobody asked for (docs/02), so an unlink that also parked a stage would be a second
  un-parking rule the docs never named;
* authorship is an audit fact the caller cannot claim: `card_links` carries no creator
  column, so the service reads the `card.linked` row's actor and the refusal names that
  author **by name** — docs/06's rule against "a fact the caller cannot act on" — while an
  L1 agent whose token reaches the same project still cannot remove it, and a human may;
* an undo of a link the board does not carry answers `ILLEGAL_MOVE` with every link this
  card really records, each named by the other card's **key** rather than by its id —
  docs/06-tools' shape, because the caller's mistake is a wrong `to_card_key` and only a
  key is something it can correct — never with success (a silent success would be a lie
  the next query could not undo); and a `type` outside docs/06's signature is refused before the
  row is even looked for, naming the one type the signature carries — docs/06-tools and
  docs/02-rules both type the argument `blocked_by`, while `parent`, `relates` and
  `split_from` rows come from `split_card`/`create_subtask`, which docs/10 puts at M2,
  so an undo over those rows is machinery this milestone never asked for;
* the four graph rules answer `CONFLICT` **while the link is written** (docs/06-conventions:
  "a graph that lets those in has no legal move left on the cards inside it") — self-link,
  duplicate, cross-project pair, `blocked_by` cycle — each with details the caller can act
  on, each writing nothing at all.

The refusals are bodies, not crashes. The CLI walk stays synchronous because the CLI owns
an event loop, and reaches the wire through `asyncio.run` around a helper — the pattern
tests/test_boundary_tools.py uses.
"""

import asyncio
import json

import httpx2
import pytest
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.events.bus import feed, publish
from kabanai.events.types import EVENT_OWNERS, EVENT_PAYLOADS
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.service import history
from kabanai.modules.cards.models import UNLINK_TYPES
from kabanai.modules.cards.service import blocker_keys, find_card, payload, raw
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

#: docs/06's `unlink_card` row, in the shape that row declares: `{card_key, type: blocked_by,
#: to_card_key, reason}` — the doc marks optional arguments with `?` and none of these
#: carries one, so a call that leaves one out is the client's own incomplete call.
UNLINK_CALL = {
    "card_key": "KBN-1",
    "type": "blocked_by",
    "to_card_key": "KBN-2",
    "reason": "the blocker was dropped before it did anything",
}
#: what a successful undo answers: the card it acted on, and the row it removed.
UNLINKED = {"key": "KBN-1", "unlinked": {"type": "blocked_by", "to_key": "KBN-2"}}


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


def _blocker(call, title: str) -> None:
    """One more card in `kaban`, created the way a human would: the link's target."""

    code, _body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the blocker card: {err}"


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _write_link(call, token: str, key: str, target: str) -> dict:
    """docs/06's `flag_card` row carries `blocked_by: card_key`; the service routes it."""

    answer = _call(token, "flag_card", {"card_key": key, "set": {"blocked_by": target}})
    assert "error" not in answer, f"the write was refused: {answer}"
    return answer


async def _state(card_ref: str) -> dict:
    """One card's whole visible row plus its links: everything an undo could change."""

    async with readonly() as conn:
        card = await raw(conn, card_ref=card_ref)
        attempts = len(await history(conn, card_ref=card_ref))
    return {
        "stage": card["stage"],
        "flags": card["flags"],
        "labels": card["labels"],
        "branch": card["branch"],
        "updated_at": card["updated_at"],
        "attempts": attempts,
        "links": sorted((row["from_card"], row["to_card"], row["type"]) for row in card["links"]),
    }


async def _pair() -> tuple[dict, dict]:
    """Both cards of this test's walk, in one comparable snapshot."""

    return await _state("KBN-1"), await _state("KBN-2")


async def _audit_rows(card_ref: str, type_name: str) -> list:
    """This card's audit rows of one type: the feed is the transaction's other half."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return await feed(conn, card_id=card.id, type_in={type_name})


async def _card_id(card_ref: str) -> str:
    """The id docs/03 keeps behind a key: an event payload names ids, not keys."""

    async with readonly() as conn:
        return (await find_card(conn, card_ref)).id


async def _bearer(name: str) -> str:
    """An actor's id, so a test can tell an id from the name a refusal may carry."""

    async with readonly() as conn:
        return (await actor_of(conn, name)).id


async def _blockers(card_ref: str) -> list[str]:
    """The keys this card is still blocked by: the derived view a pick reads."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return await blocker_keys(conn, card_id=card.id)


async def _text(card_ref: str) -> str:
    """The agent payload, so the undo reaches the form a producer actually receives."""

    async with readonly() as conn:
        return await payload(conn, card_ref=card_ref)


def test_the_undo_removes_the_row_the_door_itself_wrote(played, call) -> None:
    """End to end: one bearer writes a link and removes it with the same token.

    `played` is asked for because the walk needs the board it played: KBN-1 exists, and
    KBN-2 is the blocker this test adds beside it.
    """

    _blocker(call, "the blocker")
    token = _agent(call, "unlinker", 1)
    assert _write_link(call, token, "KBN-1", "KBN-2") == {"key": "KBN-1", "flags": {}}, (
        "blocked is a link, not a flag (docs/02)"
    )
    assert asyncio.run(_blockers("KBN-1")) == ["KBN-2"], "the write left the card blocked"

    before = asyncio.run(_pair())
    answer = _call(token, "unlink_card", UNLINK_CALL)
    assert answer == UNLINKED, "the undo answered what it removed"
    after = asyncio.run(_pair())

    assert after[0]["links"] == [], "the row is still on the card"
    assert asyncio.run(_blockers("KBN-1")) == [], "nothing blocks it any more"
    assert "BLOCKERS: none" in asyncio.run(_text("KBN-1")), "the derived view agrees"
    assert after[0]["stage"] == before[0]["stage"], "an undo parks no stage (docs/02)"
    assert after[0]["flags"] == before[0]["flags"] == {}, "an undo raises no flag"
    assert after[0]["branch"] == before[0]["branch"], "an undo is not a branch report"
    assert after[0]["attempts"] == before[0]["attempts"] == 0, "an undo is not an attempt"
    assert after[0]["updated_at"] != before[0]["updated_at"], "the bump landed with the delete"
    assert after[1] == before[1], "the undo touched the target card, docs/02 says it must not"

    rows = asyncio.run(_audit_rows("KBN-1", "card.unlinked"))
    assert len(rows) == 1, "one undo writes one audit row"
    row = rows[0]
    assert row.card_id == asyncio.run(_card_id("KBN-1")), "the row belongs to the undone card"
    assert row.payload == {
        "type": "blocked_by",
        "to_card": asyncio.run(_card_id("KBN-2")),
        "reason": UNLINK_CALL["reason"],
    }, "the undo's row says what it removed and why"
    assert row.actor_id == asyncio.run(_bearer("unlinker")), "the audit names the bearer"
    assert len(asyncio.run(_audit_rows("KBN-1", "card.linked"))) == 1, (
        "the undo erased the write's own history"
    )


def test_an_agent_cannot_remove_a_link_it_did_not_write(played, call) -> None:
    """docs/02-rules and docs/06's level row: "a link the bearer itself created"; human for any.

    The human wrote the link; the agent holds a token that reaches the same project and
    still cannot remove it. `card_links` has no creator column, so authorship is read from
    the `card.linked` row the write landed with — and the refusal names that author **by
    name**, because the caller's next act is to ask that human by name; an actor id in that
    body is a fact the caller cannot act on (docs/06).
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _blocker(call, "the blocker")
    _write_link(call, tokens["kaban"], "KBN-1", "KBN-2")
    token = _agent(call, "unlinker", 1)

    answer = _call(token, "unlink_card", UNLINK_CALL)
    assert answer["error"]["code"] == "LEVEL_REQUIRED", "an agent was let into a human act"
    assert answer["error"]["details"] == {"written_by": "llipox"}, "the refusal names the author"
    assert asyncio.run(_bearer("llipox")) not in json.dumps(answer), (
        "an actor id in that body would not be actionable"
    )
    assert asyncio.run(_blockers("KBN-1")) == ["KBN-2"], "the refusal deleted the link anyway"
    assert asyncio.run(_audit_rows("KBN-1", "card.unlinked")) == [], "a refusal writes no audit row"

    assert _call(tokens["kaban"], "unlink_card", UNLINK_CALL) == UNLINKED, (
        "docs/06's row ends at `human for any`"
    )
    assert asyncio.run(_blockers("KBN-1")) == [], "the human's undo reached the same end state"


def test_an_undo_of_a_link_the_board_does_not_carry_is_refused(played, call) -> None:
    """No silent success for an undo of nothing, and no default type either.

    The two guards are told apart by what they answer with: the missing row names
    `recorded_from_this_card` **while the card carries links to name**, the signature names
    `legal` and nothing else. docs/06-tools
    and docs/02-rules both type the argument `blocked_by`, so `parent` — a row `split_card`
    writes at M2 (docs/10) — is refused at the signature before the row is looked for.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _blocker(call, "the blocker")
    _blocker(call, "the blocker the caller asked about instead")
    assert asyncio.run(_blockers("KBN-1")) == [], "the walk wrote no link"

    answer = _call(tokens["kaban"], "unlink_card", UNLINK_CALL)
    assert answer["error"]["code"] == "ILLEGAL_MOVE", "an undo of nothing answered success"
    assert answer["error"]["details"] == {
        "recorded_from_this_card": []
    }, "the refusal says what this card actually carries"
    assert asyncio.run(_audit_rows("KBN-1", "card.unlinked")) == [], "the refusal audited itself"

    # The empty list above cannot tell "this card records nothing" from "the refusal looked
    # at nothing", so the same question is asked again once the card really does carry a
    # link — and asked about a *different* card. docs/06-tools names this shape on purpose:
    # a wrong `to_card_key` is the caller's own mistake to fix, so the answer has to be in
    # the vocabulary the caller used (`to_card_key`, not an id) and must name a card the
    # caller did not ask about, which no implementation reading the wrong side of the link
    # can produce.
    _write_link(call, tokens["kaban"], "KBN-1", "KBN-2")
    wrong_target = _call(
        tokens["kaban"], "unlink_card", dict(UNLINK_CALL, to_card_key="KBN-3")
    )
    assert wrong_target["error"]["code"] == "ILLEGAL_MOVE", (
        "an undo of a link nobody recorded answered success"
    )
    assert "KBN-3" in wrong_target["error"]["message"], (
        f"the refusal did not name the card it was asked about: {wrong_target['error']}"
    )
    assert wrong_target["error"]["details"] == {
        "recorded_from_this_card": [{"to_card_key": "KBN-2", "type": "blocked_by"}]
    }, (
        "the refusal did not name, in the caller's own vocabulary, the link this card does"
        " carry — so the caller cannot fix a wrong `to_card_key` from the answer"
    )
    assert asyncio.run(_blockers("KBN-1")) == ["KBN-2"], "the refused undo deleted the real link"
    assert asyncio.run(_audit_rows("KBN-1", "card.unlinked")) == [], "the refusal audited itself"

    wrong = _call(tokens["kaban"], "unlink_card", dict(UNLINK_CALL, type="blocks"))
    assert wrong["error"]["code"] == "ILLEGAL_MOVE", "a type outside the schema deleted a row"
    assert wrong["error"]["legal"] == sorted(UNLINK_TYPES), (
        "the refusal names the type docs/06's row carries"
    )
    assert "details" not in wrong["error"], (
        "an unknown type was refused as a missing row rather than as an outside signature"
    )
    assert asyncio.run(_audit_rows("KBN-1", "card.unlinked")) == []

    parent = _call(tokens["kaban"], "unlink_card", dict(UNLINK_CALL, type="parent"))
    assert parent["error"]["code"] == "ILLEGAL_MOVE", (
        "the undo was offered for rows the M2 machinery writes"
    )
    assert parent["error"]["legal"] == sorted(UNLINK_TYPES), (
        "the tool widened its own signature past docs/06's row"
    )
    assert "details" not in parent["error"]
    assert asyncio.run(_audit_rows("KBN-1", "card.unlinked")) == []


def test_the_graph_rules_are_refused_while_the_link_is_written(played, call) -> None:
    """docs/06-conventions, checked before the row lands: four refusals, one code, no writes.

    A graph that lets a self-link, a duplicate, a cross-project pair or a `blocked_by`
    cycle in "has no legal move left on the cards inside it", so the rule is a refusal
    written while the link is written — and each refusal carries what the caller needs to
    fix it: the pair's two projects, the cycle's card keys in order.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _blocker(call, "the blocker")
    _write_link(call, tokens["kaban"], "KBN-1", "KBN-2")
    before = asyncio.run(_pair())

    self_link = _call(
        tokens["kaban"], "flag_card", {"card_key": "KBN-1", "set": {"blocked_by": "KBN-1"}}
    )
    assert self_link["error"]["code"] == "CONFLICT", "a card was allowed to block itself"
    assert "KBN-1" in self_link["error"]["message"], "the refusal names the card it refused"

    duplicate = _call(
        tokens["kaban"], "flag_card", {"card_key": "KBN-1", "set": {"blocked_by": "KBN-2"}}
    )
    assert duplicate["error"]["code"] == "CONFLICT", "a link was recorded twice"
    assert len(asyncio.run(_audit_rows("KBN-1", "card.linked"))) == 1, "the duplicate audited twice"

    foreign = _call(
        tokens["kaban"], "flag_card", {"card_key": "KBN-1", "set": {"blocked_by": "KLD-1"}}
    )
    assert foreign["error"]["code"] == "CONFLICT", "a link was allowed across projects"
    assert set(foreign["error"]["details"]) == {"from_project", "to_project"}, (
        "the refusal names both projects the pair lives in"
    )

    cycle = _call(
        tokens["kaban"], "flag_card", {"card_key": "KBN-2", "set": {"blocked_by": "KBN-1"}}
    )
    assert cycle["error"]["code"] == "CONFLICT", "a blocked_by cycle was allowed to close"
    assert cycle["error"]["details"] == {"cycle": ["KBN-1", "KBN-2"]}, (
        "the refusal must name the cards on the cycle, in order"
    )

    after = asyncio.run(_pair())
    first, second = asyncio.run(_card_id("KBN-1")), asyncio.run(_card_id("KBN-2"))
    assert after[0]["links"] == [(first, second, "blocked_by")], "a refused write left a row"
    assert after[1]["links"] == [], "the refused cycle wrote a row"
    assert after[0]["flags"] == before[0]["flags"], (
        "a refused write left a flag behind: the whole transaction rolls back"
    )
    assert after[0]["updated_at"] == before[0]["updated_at"], "a refusal bumped the card it refused"


async def test_the_undo_advertises_the_arguments_its_row_declares() -> None:
    """Discovery is docs/06's signature: four names, none of them optional."""

    async with Client(Door().server, raise_exceptions=True) as client:
        schemas = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
    schema = schemas["unlink_card"]
    assert schema["required"] == ["card_key", "type", "to_card_key", "reason"], (
        "docs/06 marks optional arguments with `?` and none of these carries one"
    )
    assert sorted(schema["properties"]) == ["card_key", "reason", "to_card_key", "type"]


async def test_the_undo_event_is_owned_and_shaped_before_it_lands(board) -> None:
    """docs/09's ownership rule, for the one name this card adds to the bus."""

    assert EVENT_OWNERS["card.unlinked"] == "cards", "the undo belongs to the cards module"
    assert set(EVENT_PAYLOADS["card.unlinked"].model_fields) == {
        "type",
        "to_card",
        "reason",
    }, "the shape is what the row writes"

    async with readonly() as conn:
        with pytest.raises(ValidationError) as missing:
            await publish(
                conn,
                module="cards",
                type="card.unlinked",
                project_id="project-1",
                payload={"type": "blocked_by"},
            )
    assert "to_card" in str(missing.value), "the registered shape is the one the bus reads"

    async with readonly() as conn:
        with pytest.raises(ValueError) as foreign:
            await publish(
                conn,
                module="attempts",
                type="card.unlinked",
                project_id="project-1",
                payload={"type": "blocked_by", "to_card": "card-1", "reason": "dropped"},
            )
    assert "belongs to module cards, not attempts" in str(foreign.value), (
        "the owner is registered, not assumed"
    )
