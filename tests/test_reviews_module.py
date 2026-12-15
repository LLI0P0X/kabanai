"""KBN-73: the reviews module owns `review.done`, and a review routes as 02 says.

The card the milestone opens with: the event type already named a module the
tree did not have, and the budget query already counted a fact nobody could
write. What the four acceptance items owe, and where each is walked here:

* **module-owns-the-event** — the bus accepts the publish from `reviews` and
  still raises for any other module (the ownership half of
  tests/test_event_owners.py reads the same registration; this file proves the
  bus from both sides against a real board).
* **review-fails-land** — a failed review is filed **through the tool** over
  the wire and the board is read back **through verbs**: the card in `ready`,
  the per-item notes present as comments naming their item, the budget counted
  at the level of whoever produced the reviewed attempt, and **no second
  attempt row**. The charge is then walked to its end: a second failed review
  exhausts `escalation.attempt_budget_per_level` and raises `min_level`, read
  back off `card show` — the count is a fact the card carries, not only a
  query's return.
* **review-passes-move** — an all-pass review moves the card on the 02
  diagram's only arrow out (`in_review → done`), through `cards.service.move`,
  so the ledger gate still applies: the merged branch is reported first, by
  the verb that reports it. And the reviewer is never the producer: the
  producer filing the review of the attempt it produced is refused, as is an
  L1 agent (docs/05's sentence, now true of the built tool), as is a human
  without the role, and `risk=high` is a human's alone.
* **the-boundary-is-gone** — read in the docs commit and in
  tests/test_boundary_tools.py / tests/test_mcp_tools.py, whose boundary sets
  no longer carry the row.

The ruling the card asked for is walked too, in its negative half: the tool
executes nothing and holds no stage rule of its own — the board's guards
answer instead, and the one transaction rolls a refused filing back whole:
no event, no comment, no stage. The corners are walked where they are
claimed: `review_queue` refuses by the move's legality, `in_progress`
refuses by the ownership rule, and a card parked in `refinement` **accepts**
the fail review and routes it exactly as one anywhere else — the recorded
decision of the KBN-73 review, which the row's first prose got wrong by
claiming every stage but `in_review` refused.

The wire helper is the one tests/test_boundary_tools.py uses: a door of its
own per call, the bearer presented as the MCP stack presents it, and the
structured body read back as the client reads it.
"""

import asyncio

import httpx2
import pytest
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.core.errors import MALFORMED_ARGUMENT, Rejected
from kabanai.events.bus import feed, publish
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.actors.service import level_of
from kabanai.modules.attempts.service import failures_at_level
from kabanai.modules.cards.service import find_card
from kabanai.modules.reviews.service import record
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The two acceptance items every walked card carries, and the notes a failed
#: review attaches to them (docs/02-reviews: per-item notes as comments).
ITEMS = [
    {"id": "a1", "text": "the attempt closes cleanly", "verify": "test"},
    {"id": "a2", "text": "the counter is exposed", "verify": "manual"},
]
NOTE_A1 = "the retry counter is never exposed"
NOTE_A2 = "the metric name matches the spec"
#: The sha a merged branch report carries. The board believes reports (07-mvp)
#: and the `done` gate reads the ledger's `status`, never a repository.
MERGED_SHA = "b" * 40


# ---------------------------------------------------------------- the wire


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One call over the wire, through a door of its own: the body it answered."""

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


def _review(token: str, key: str, attempt: str, items: list, verdict: str) -> dict:
    """`record_review` over the wire: the filing every walk below starts from."""

    return _call(
        token,
        "record_review",
        {"card_key": key, "attempt_id": attempt, "items": items, "verdict": verdict},
    )


# ------------------------------------------------------- the board's verbs


def _agent_token(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _shaped_card(call, title: str) -> str:
    """A card carrying the two acceptance items, shaped to `ready` by its owner."""

    argv = ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    for item in ITEMS:
        argv += ["--acceptance", f"{item['id']}|{item['text']}|{item['verify']}"]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    key = str(body["key"])
    for stage, reason in (("refinement", "shaped"), ("ready", "ready for a producer")):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the shape move to {stage}: {err}"
    return key


def _produced(call, key: str, producer: str) -> str:
    """The producer's whole walk: claim, close, and the card waiting in review."""

    code, body, err = call(["attempt", "claim", key, "--actor", producer])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(body["attempt"])
    code, _body, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"
    code, _body, err = call(
        ["card", "move", key, "--to", "review_queue", "--actor", producer, "--reason", "done"]
    )
    assert code == 0, f"the board refused the review_queue move: {err}"
    return attempt


def _in_review(call, key: str, reviewer: str) -> None:
    """The door that admits a reviewer: `in_review`, by the 02 gate's own rules."""

    code, _body, err = call(
        ["card", "move", key, "--to", "in_review", "--actor", reviewer, "--reason", "reviewing"]
    )
    assert code == 0, f"the board refused the in_review move: {err}"


def _show(call, key: str) -> dict:
    code, body, err = call(["card", "show", key])
    assert code == 0, f"the board refused the read: {err}"
    return dict(body)


def _comments(call, key: str) -> list:
    code, body, err = call(["card", "comments", key])
    assert code == 0, f"the board refused the comment read: {err}"
    return body if isinstance(body, list) else []


def _attempts(call, key: str) -> list:
    code, body, err = call(["attempt", "history", "--card", key])
    assert code == 0, f"the board refused the history read: {err}"
    return body if isinstance(body, list) else []


def _events(call, key: str) -> list:
    code, body, err = call(["events", "show", "--card", key])
    assert code == 0, f"the board refused the feed read: {err}"
    return body if isinstance(body, list) else []


def _counted(call, key: str, name: str) -> list:
    """The feed rows of one type — the audit half of every walk."""

    return [row for row in _events(call, key) if row["type"] == name]


async def _actor_id(name: str) -> str:
    async with readonly() as conn:
        return (await actor_of(conn, name)).id


async def _budget(key: str, level: int) -> int:
    """The count the budget query holds for one level — read, never retyped."""

    async with readonly() as conn:
        card = await find_card(conn, key)
        return await failures_at_level(conn, card_id=card.id, level=level)


def _budget_of(call, key: str, name: str) -> int:
    """The same count from a synchronous test, at the actor's own level."""

    async def read() -> int:
        who = await _actor_id(name)
        async with readonly() as conn:
            card = await find_card(conn, key)
            level = await level_of(conn, project_id=card.project_id, actor_id=who)
        assert level is not None
        return await _budget(key, level)

    return asyncio.run(read())


# ------------------------------------------------- acceptance item one: the event


async def test_the_bus_accepts_the_owner_and_refuses_a_foreign_module(board) -> None:
    """`review.done` belongs to `reviews`: the bus takes it from that module
    alone, and the row lands with the registered shape (docs/09-enforcement).
    """

    async with transaction() as conn:
        await publish(
            conn,
            module="reviews",
            type="review.done",
            project_id="project-1",
            card_id="card-1",
            attempt_id="attempt-1",
            actor_id="actor-1",
            payload={
                "attempt_id": "attempt-1",
                "verdict": "fail",
                "items": [{"id": "a1", "pass": False}],
            },
        )
    async with readonly() as conn:
        rows = await feed(conn, project_id="project-1", type_in={"review.done"})
        assert len(rows) == 1, "the owner's publish did not land"
        assert rows[0].payload["verdict"] == "fail"
        with pytest.raises(ValueError) as failure:
            await publish(
                conn,
                module="cards",
                type="review.done",
                project_id="project-1",
                payload={"attempt_id": "attempt-1", "verdict": "fail", "items": []},
            )
    assert "belongs to module reviews, not cards" in str(failure.value)


# --------------------------------------- acceptance item two: the fail routing


def test_a_failed_review_lands_the_routing_end_to_end(played, call) -> None:
    """The walk the card names: filed through the tool, read back through verbs.

    A failed review returns the card to `ready` (docs/02-reviews), attaches
    every item note as a comment of its own, charges the budget of the level of
    whoever produced the reviewed attempt, and creates **no second attempt
    row** — the `review.done` event carries the `attempt_id` and the counting
    query reads it (docs/03-notes).
    """

    key = _shaped_card(call, "a card the review fails")
    _agent_token(call, "producer", 1)
    reviewer_token = _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")

    answer = _review(
        reviewer_token,
        key,
        attempt,
        [
            {"id": "a1", "pass": False, "note": NOTE_A1},
            {"id": "a2", "pass": True, "note": NOTE_A2},
        ],
        "fail",
    )
    assert answer == {"key": key, "verdict": "fail", "stage": "ready"}, answer

    # The card is back where a failed review sends it, read through the verb.
    assert _show(call, key)["stage"] == "ready"

    # The per-item notes are comments, each naming its item, each the reviewer's.
    reviewer_id = asyncio.run(_actor_id("reviewer"))
    notes = {row["text"]: row["actor_id"] for row in _comments(call, key)}
    assert notes == {
        f"review note [a1]: {NOTE_A1}": reviewer_id,
        f"review note [a2]: {NOTE_A2}": reviewer_id,
    }, notes

    # No second attempt row: the review charged the budget without one.
    assert len(_attempts(call, key)) == 1, "a failed review created a second attempt row"

    # The event carries the attempt id and the verdicts, and the routing is audited.
    done = _counted(call, key, "review.done")
    assert len(done) == 1
    assert done[0]["payload"]["verdict"] == "fail"
    assert done[0]["payload"]["attempt_id"] == attempt
    assert done[0]["actor_id"] == reviewer_id
    moves = _counted(call, key, "card.moved")
    assert moves[-1]["payload"]["to_stage"] == "ready"
    assert len(_counted(call, key, "comment.added")) == 2

    # The budget leg: one failure counted at the producer's level (an L1).
    assert _budget_of(call, key, "producer") == 1


def test_two_failed_reviews_charge_the_budget_until_it_escalates(played, call) -> None:
    """The charge is a fact the card carries, not only a query's return.

    docs/02-attempt-budget: `escalation.attempt_budget_per_level` (2) failures
    at one level raise `min_level`. Two failed reviews of two attempts of one
    L1 producer exhaust it, and the raise lands in the review's own
    transaction — read back off `card show`, the verb the next producer uses.
    """

    key = _shaped_card(call, "a card too hard for one reviewer pass")
    _agent_token(call, "producer", 1)
    reviewer_token = _agent_token(call, "reviewer", 2)

    first = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")
    answer = _review(
        reviewer_token,
        key,
        first,
        [{"id": "a1", "pass": False, "note": NOTE_A1}],
        "fail",
    )
    assert answer["stage"] == "ready"
    assert _show(call, key)["min_level"] == 1, "one failure must not escalate"

    second = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")
    answer = _review(
        reviewer_token,
        key,
        second,
        [{"id": "a2", "pass": False, "note": NOTE_A2}],
        "fail",
    )
    assert answer["stage"] == "ready"
    assert len(_attempts(call, key)) == 2, "the second review must not add an attempt row"

    # The exhaustion raises in the review's own transaction, and the audit row
    # names the failures that did it.
    assert _show(call, key)["min_level"] == 2, "the budget charge did not escalate"
    escalated = _counted(call, key, "card.escalated")
    assert len(escalated) == 1
    assert escalated[0]["payload"] == {"from_level": 1, "to_level": 2, "failures": 2}


def test_an_over_cap_note_refuses_the_whole_filing(played, call) -> None:
    """docs/09-config: `card.comment` is one comment's cap — a long verdict is
    split into comments and **never cut**, and a note over the cap refuses the
    filing whole: no `review.done`, no comments, no stage, the card stays where
    the review found it (docs/04 rule 4, the read side of the same rule).
    """

    key = _shaped_card(call, "a card with a very long note")
    _agent_token(call, "producer", 1)
    reviewer_token = _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")

    # Over `limits.card_payload_tokens` (1200, chars/4 fallback: 4800 chars).
    long_note = "x" * 6000
    answer = _review(
        reviewer_token,
        key,
        attempt,
        [{"id": "a1", "pass": False, "note": long_note}],
        "fail",
    )
    error = answer["error"]
    assert error["code"] == "BUDGET", answer
    assert error["details"]["subject"] == "card.comment"
    assert _show(call, key)["stage"] == "in_review", "the refused review moved the card"
    assert not _counted(call, key, "review.done"), "the refused review wrote its event"
    assert not _comments(call, key), "the refused review wrote a comment"


# ---------------------------------------- acceptance item three: the pass move


def test_an_all_pass_review_moves_the_card_to_done(played, call) -> None:
    """The 02 diagram's only arrow out of `in_review` is `done`, and the move
    runs through `cards.service.move` — so the ledger gate still applies: the
    merged branch is reported by the verb that reports it, **before** the pass
    closes the card. The pass attaches no comments: 02-reviews ties the notes
    to the failed review, and a passing item's note lives in the event.
    """

    key = _shaped_card(call, "a card the review passes")
    _agent_token(call, "producer", 1)
    reviewer_token = _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")

    branch = f"kaban/{key}-the-pass"
    code, _body, err = call(
        ["branch", "link", key, branch, "--base", "main", "--actor", "producer"]
    )
    assert code == 0, f"the board refused the branch link: {err}"
    code, _body, err = call(
        ["branch", "report", key, branch, "merged", MERGED_SHA, "--actor", "producer"]
    )
    assert code == 0, f"the board refused the merged report: {err}"

    answer = _review(
        reviewer_token,
        key,
        attempt,
        [{"id": "a1", "pass": True}, {"id": "a2", "pass": True, "note": NOTE_A2}],
        "pass",
    )
    assert answer == {"key": key, "verdict": "pass", "stage": "done"}, answer
    assert _show(call, key)["stage"] == "done"
    assert _comments(call, key) == [], "a passing review attached notes as comments"
    done = _counted(call, key, "review.done")
    assert len(done) == 1
    assert done[0]["payload"]["verdict"] == "pass"
    assert done[0]["payload"]["items"][1] == {"id": "a2", "pass": True, "note": NOTE_A2}
    assert len(_attempts(call, key)) == 1


def test_the_producer_may_not_review_the_attempt_it_produced(played, call) -> None:
    """docs/02: a reviewer may not be the same actor that produced the attempt.

    The `move_stage` `in_review` gate refuses the producer at the door; the
    review itself refuses it too, because the review names the attempt — and
    the refusal writes nothing: no event, no comment, the card stays in review.
    The bearer is the producer's own token: the rule reads the pairing of the
    actor with the attempt, and only that actor can present it.

    The producer is at **level 2**, on purpose: an L1 producer would be refused
    by the level gate before the producer rule ever ran, and a pin only the
    level gate can fire is a pin that never saw this rule (the mutation run of
    KBN-73 recorded exactly that false pass). At level 2 nothing but the
    producer rule can refuse the filing.
    """

    key = _shaped_card(call, "a card its producer tries to review")
    producer_token = _agent_token(call, "producer", 2)
    _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")
    # The door admits a reviewer; the producer is not one, so the reviewer moves it.
    _in_review(call, key, "reviewer")

    answer = _review(producer_token, key, attempt, [{"id": "a1", "pass": True}], "pass")
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert attempt in answer["error"]["message"], "the refusal names the attempt"
    assert _show(call, key)["stage"] == "in_review", "the refused review moved the card"
    assert not _counted(call, key, "review.done"), "the refused review wrote its event"


def test_an_l1_stranger_review_is_level_required(played, call) -> None:
    """docs/05's sentence, now true of the built tool: an L1 agent calling
    `record_review` gets `LEVEL_REQUIRED`, never a silent pass — and the
    refusal names the level the review needs and the one the caller carries.
    """

    key = _shaped_card(call, "a card reviewed above its level")
    _agent_token(call, "producer", 1)
    _agent_token(call, "reviewer", 2)
    l1 = _agent_token(call, "l1-stranger", 1)
    attempt = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")

    answer = _review(l1, key, attempt, [{"id": "a1", "pass": True}], "pass")
    assert answer["error"]["code"] == "LEVEL_REQUIRED", answer
    assert answer["error"]["details"] == {"required": 2, "actual": 1}
    assert _show(call, key)["stage"] == "in_review", "the refused review moved the card"
    assert not _counted(call, key, "review.done")


def test_risk_high_needs_a_human_and_a_maintainer_may_file_it(played, call) -> None:
    """docs/02-reviews: an L2 review suffices for `risk=low|medium`;
    `risk=high` requires a human. The agent's refusal is `ROLE_REQUIRED`, and
    the human maintainer's filing lands — the card ready, the notes comments.
    """

    key = _shaped_card(call, "a risky card")
    code, _body, err = call(["card", "flag", key, "--actor", "llipox", "--set", "risk=high"])
    assert code == 0, f"the board refused the risk flag: {err}"
    _agent_token(call, "producer", 1)
    reviewer_token = _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")

    agent_answer = _review(
        reviewer_token,
        key,
        attempt,
        [{"id": "a1", "pass": False, "note": NOTE_A1}],
        "fail",
    )
    assert agent_answer["error"]["code"] == "ROLE_REQUIRED", agent_answer
    assert _show(call, key)["stage"] == "in_review", "the refused review moved the card"

    # `played` carries nadia as a maintainer of kaban; her token is the human's.
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", "nadia"])
    assert code == 0, f"the board refused to mint a token: {err}"
    human_answer = _review(
        str(body["token"]),
        key,
        attempt,
        [{"id": "a1", "pass": False, "note": NOTE_A1}],
        "fail",
    )
    assert human_answer == {"key": key, "verdict": "fail", "stage": "ready"}, human_answer
    assert _show(call, key)["stage"] == "ready"


def test_a_human_without_the_role_is_refused(played, call) -> None:
    """docs/06's row types a human reviewer `maintainer+`: a member is refused
    as `move_stage`'s `in_review` gate refuses one, and the refusal writes nothing.
    """

    key = _shaped_card(call, "a card reviewed by a member")
    code, _body, err = call(["human", "add", "vec", "--project", "kaban", "--role", "member"])
    assert code == 0, f"the board refused the human: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", "vec"])
    assert code == 0, f"the board refused to mint a token: {err}"
    _agent_token(call, "producer", 1)
    _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")
    _in_review(call, key, "reviewer")

    answer = _review(
        str(body["token"]),
        key,
        attempt,
        [{"id": "a1", "pass": True}],
        "pass",
    )
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert "maintainer" in answer["error"]["message"]
    assert _show(call, key)["stage"] == "in_review"
    assert not _counted(call, key, "review.done")


# ------------------------------------------- the ask's own grammar, before the board


def test_the_verdict_must_agree_with_the_items(played, call) -> None:
    """docs/02-reviews gives the overall verdict as all pass, so one ask may
    not carry a verdict its items contradict, and the verdict vocabulary is
    the two words the rule and the counting query name. The ask is read before
    the board: the refusal names a key the board never made, and the board is
    silent across every case.
    """

    before = len(_events(call, "KBN-1"))
    disagree = _review(
        played["tokens"]["kaban"],  # type: ignore[index]
        "KBN-1",
        "an-attempt-the-board-never-made",
        [{"id": "a1", "pass": False}],
        "pass",
    )
    assert disagree["error"]["code"] == "MALFORMED_ARGUMENT", disagree
    assert disagree["error"]["details"]["failing"] == ["a1"]
    assert disagree["error"]["details"]["derived"] == "fail"
    backwards = _review(
        played["tokens"]["kaban"],  # type: ignore[index]
        "KBN-1",
        "an-attempt-the-board-never-made",
        [{"id": "a1", "pass": True}],
        "fail",
    )
    assert backwards["error"]["code"] == "MALFORMED_ARGUMENT", backwards
    assert backwards["error"]["details"]["derived"] == "pass"
    third_word = _review(
        played["tokens"]["kaban"],  # type: ignore[index]
        "KBN-1",
        "an-attempt-the-board-never-made",
        [{"id": "a1", "pass": True}],
        "approved",
    )
    assert third_word["error"]["code"] == "ILLEGAL_MOVE", third_word
    assert third_word["error"]["legal"] == ["fail", "pass"]
    assert len(_events(call, "KBN-1")) == before, "the refused asks touched the feed"


def test_an_item_outside_the_grammar_is_refused(played, call) -> None:
    """docs/06 types an item `{id, pass, note?}`: every part is asked for
    separately, so the refusal names one part and shows the item as sent — the
    `complete_attempt` item precedent, read here before the board is.
    """

    cases = [
        ([{"pass": True}], "id"),
        ([{"id": "", "pass": True}], "id"),
        ([{"id": "a1", "pass": "yes"}], "pass"),
        ([{"id": "a1", "pass": True, "note": ""}], "note"),
        ([{"id": "a1", "pass": True, "note": None}], "note"),
    ]
    for items, field in cases:
        answer = _review(
            played["tokens"]["kaban"],  # type: ignore[index]
            "KBN-1",
            "an-attempt-the-board-never-made",
            items,
            "pass",
        )
        assert answer["error"]["code"] == "MALFORMED_ARGUMENT", (items, answer)
        assert answer["error"]["details"]["field"] == field, (items, answer)
        assert answer["error"]["details"]["index"] == 0, (items, answer)


def test_an_empty_items_list_names_no_verdict(played, call) -> None:
    """The empty-ask family (KBN-45, KBN-71): a review that named no item
    verdict asked for a review and carried none, and the alternative answer is
    a `review.done` row saying nothing was reviewed.
    """

    answer = _review(
        played["tokens"]["kaban"],  # type: ignore[index]
        "KBN-1",
        "an-attempt-the-board-never-made",
        [],
        "pass",
    )
    assert answer["error"]["code"] == "MALFORMED_ARGUMENT", answer
    assert "no item verdicts" in answer["error"]["message"]


async def test_an_item_that_is_not_an_object_is_refused_at_the_service(board) -> None:
    """The transport types `items` as a list of objects, so a non-object item
    never arrives over the wire (docs/06-conventions: the case a transport
    reads first) — and the service holds the guard anyway, because the ask is
    read before the board and the same value must answer the same body at
    either end of the wire.
    """

    async with transaction() as conn:
        with pytest.raises(Rejected) as failure:
            await record(
                conn,
                card_ref="KBN-1",
                attempt_ref="an-attempt-the-board-never-made",
                items=["a1"],  # type: ignore[list-item]
                verdict="fail",
                actor_id="an-actor-the-board-never-made",
            )
    assert failure.value.data.code == MALFORMED_ARGUMENT
    details = failure.value.data.details
    assert details is not None, "the refusal names the part that failed"
    assert details["field"] == "id"


# ------------------------------------------- the board's own answers, not rules here


def test_an_attempt_of_another_card_is_a_conflict(played, call) -> None:
    """The review names a card and an attempt; an attempt produced on another
    card is a pairing the board refuses `CONFLICT` (docs/06: the write collides
    with state already recorded), naming both — the budget charge is keyed to
    the reviewed attempt's card, so a foreign pairing would charge the wrong one.
    """

    key = _shaped_card(call, "a card reviewed against another card's attempt")
    other = _shaped_card(call, "a card whose attempt is named by mistake")
    _agent_token(call, "producer", 1)
    code, body, err = call(["attempt", "claim", other, "--actor", "producer"])
    assert code == 0, f"the board refused the claim: {err}"
    foreign = str(body["attempt"])

    answer = _review(played["tokens"]["kaban"], key, foreign, [{"id": "a1", "pass": True}], "pass")  # type: ignore[index]
    assert answer["error"]["code"] == "CONFLICT", answer
    assert answer["error"]["details"] == {"card": key, "attempt": foreign}
    assert _show(call, key)["stage"] == "ready", "the refused review moved the card"


def test_a_fail_review_from_review_queue_refuses_by_legality(played, call) -> None:
    """One corner of the no-stage-rule ruling: `review_queue` names `in_review`
    alone, so the move a fail review names is not in its legal set, `move`
    refuses it, and the one transaction rolls the review back with it — no
    event, no comment, the card keeps its stage. The state machine answers,
    and the answer is the state machine's, not a second rule beside it.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    key = _shaped_card(call, "a card reviewed before the door admitted one")
    _agent_token(call, "producer", 1)
    _agent_token(call, "reviewer", 2)
    attempt = _produced(call, key, "producer")  # the card waits in review_queue

    answer = _review(
        tokens["kaban"],
        key,
        attempt,
        [{"id": "a1", "pass": False, "note": NOTE_A1}],
        "fail",
    )
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert _show(call, key)["stage"] == "review_queue", "the refused review moved the card"
    assert not _counted(call, key, "review.done"), "the refused review wrote its event"
    assert not _comments(call, key), "the refused review wrote a comment"


def test_a_fail_review_from_in_progress_refuses_by_ownership(played, call) -> None:
    """The second corner: `in_progress` does name `ready` as a legal move, but
    the ownership rule beside it names only the lease holder or the last
    attempt's actor — and that actor is the producer, whom the reviewer rule
    already refuses. A reviewer's filing is answered `STALE_LEASE` while the
    producer's lease stands, and the one transaction rolls the review back
    whole: no event, no comment, the card keeps its stage.
    """

    key = _shaped_card(call, "a card reviewed while the lease stands")
    _agent_token(call, "producer", 1)
    reviewer_token = _agent_token(call, "reviewer", 2)
    code, body, err = call(["attempt", "claim", key, "--actor", "producer"])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(body["attempt"])

    answer = _review(
        reviewer_token,
        key,
        attempt,
        [{"id": "a1", "pass": False, "note": NOTE_A1}],
        "fail",
    )
    assert answer["error"]["code"] == "STALE_LEASE", answer
    assert _show(call, key)["stage"] == "in_progress", "the refused review moved the card"
    assert not _counted(call, key, "review.done"), "the refused review wrote its event"
    assert not _comments(call, key), "the refused review wrote a comment"


def test_a_fail_review_of_a_card_parked_in_refinement_lands(played, call) -> None:
    """The recorded decision of the KBN-73 review, walked: `refinement` names
    `ready` as a legal move and no guard stands beside it for a reviewer, so a
    fail review of a card parked there routes exactly as one anywhere else —
    the card to `ready`, the note as a comment of its own, the budget charged
    at the producer's level, and no second attempt row.

    The producer is at level 2 because entering `refinement` is, and the
    reviewer is a different actor because the reviewer rule refuses the
    producer's own filing. This is the pin the review's finding demanded: the
    prose claimed every stage but `in_review` refused, `refinement`
    contradicted it, and the corner is now walked where it is claimed.
    """

    key = _shaped_card(call, "a card parked in refinement and failed there")
    _agent_token(call, "producer", 2)
    reviewer_token = _agent_token(call, "reviewer", 2)
    code, body, err = call(["attempt", "claim", key, "--actor", "producer"])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(body["attempt"])
    code, _body, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"
    code, _body, err = call(
        ["card", "move", key, "--to", "refinement", "--actor", "producer", "--reason", "parked"]
    )
    assert code == 0, f"the board refused the park: {err}"

    answer = _review(
        reviewer_token,
        key,
        attempt,
        [{"id": "a1", "pass": False, "note": NOTE_A1}],
        "fail",
    )
    assert answer == {"key": key, "verdict": "fail", "stage": "ready"}, answer
    assert [row["text"] for row in _comments(call, key)] == [f"review note [a1]: {NOTE_A1}"]
    assert len(_attempts(call, key)) == 1, "the review created a second attempt row"
    assert _budget_of(call, key, "producer") == 1