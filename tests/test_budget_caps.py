"""Budgets measure, compare and refuse; nothing truncates (docs/04, docs/09).

A violation carries the measured count and the cap so the producer can compress
and resend. These tests take the caps from the settings model, which is what
pins the "no magic numbers" rule: a service that hard-coded 80 would report a
cap these tests could not reproduce.

The card payload cap (`measured-not-truncated`, KBN-6's acceptance) is measured
over the *rendered* payload — the text docs/04 "Agent-facing payload" shows —
so the second half of this file drives a card through the renderer and asks the
same card what the fields behind it say. The caps are settings keys, so the
tests move them (`KABANAI_LIMITS__CARD_PAYLOAD_TOKENS` and friends) instead of
feeding a number a service could have invented.

The last group is the same mechanism pointed at an **actor** instead of at a piece of
text: `actor.live_leases` against the effective `worker.max_concurrent_attempts`
(docs/05-pickup, docs/09-config). It refuses differently from a payload cap,
because the two callers ask differently — a pick named no card, so capacity empties
its queue and the answer is the plain `NO_TASK` an empty queue gets; a claim named
one, so the answer is `BUDGET` with the four numbers. And the cap is asked of agents
only: a human is not a runner (docs/09 says so outright), so the question never
arises for one, and that half is proven on a board that is capped.
"""

import asyncio
import json
import sys
import types

import pytest
from kabanai.cli import main
from kabanai.core.config import ProjectSettings, resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.core.errors import BUDGET, Rejected
from kabanai.core.limits import (
    FALLBACK_CHARS_PER_TOKEN,
    TOKENIZER_MODULE_ENV,
    count_tokens,
    require_chars,
    require_count,
    require_tokens,
    require_words,
)
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.repo import live_for
from kabanai.modules.cards.service import link, payload, raw, unlink, update

CAPS = ProjectSettings()  # the defaults every board starts from

#: The CLI caller runs its own event loop, so these tests stay synchronous and
#: read the board through `asyncio.run` around a helper (the pattern tests/
#: test_migrations.py uses): `asyncio.run` cannot nest inside a running loop.
#: Field edits now answer at both doors — the MCP `update_card` tool and its
#: terminal sibling `card update` (KBN-45) — and this file drives the one
#: service function both doors call; the REST surface is read-only until M3
#: (docs/06).
async def _card_payload(card_ref: str, include_debriefs: int | None = None) -> str:
    async with readonly() as conn:
        return await payload(conn, card_ref=card_ref, include_debriefs=include_debriefs)


#: The CLI words these tests reuse, so each call fits the line limit and the
#: flags stay visible next to the assertion that reads them.
def _add_card(title: str) -> list[str]:
    """One card on the test board."""

    return ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]


def _make_claimable(stage: str) -> list[str]:
    """One step of the walk a `backlog` card needs before a claim is legal."""

    return ["card", "move", "KBN-1", "--to", stage, "--actor", "llipox", "--reason", "walk"]


def _debrief(attempt: str, summary: str) -> list[str]:
    """`attempt debrief` with the failure class the routing table needs."""

    return ["attempt", "debrief", attempt, "--class", "too_hard", "--summary", summary]


async def _edited(card_ref: str, actor_ref: str, fields: dict) -> None:
    """One transaction the payload cap should refuse, so nothing lands."""

    async with transaction() as conn:
        await update(
            conn,
            card_ref=card_ref,
            actor_id=(await actor_of(conn, actor_ref)).id,
            fields=fields,
        )


# The two verbs that ask a caller for a `reason` (docs/06: `move_stage`, `unlink_card`).
# `unlink_card` has no CLI verb — the CLI's `branch` group is about branch reports, and
# blocker links arrive and leave through MCP and REST — so the undo is driven at the
# service door, the way `update` is driven above.

async def _link_blockers() -> None:
    """One `blocked_by` link the undo below will be asked to explain."""

    async with transaction() as conn:
        await link(
            conn,
            from_ref="KBN-1",
            to_ref="KBN-2",
            type="blocked_by",
            actor_id=(await actor_of(conn, "llipox")).id,
        )


async def _undo(reason: str | None) -> None:
    """`unlink_card`, with the reason the caller states."""

    async with transaction() as conn:
        await unlink(
            conn,
            from_ref="KBN-1",
            to_ref="KBN-2",
            type="blocked_by",
            actor_id=(await actor_of(conn, "llipox")).id,
            reason=reason,
        )


async def _links(card_ref: str) -> list[dict]:
    """The links the card records, through docs/06's exact view of it."""

    async with readonly() as conn:
        return list((await raw(conn, card_ref=card_ref))["links"])


def test_a_violation_quotes_both_numbers() -> None:
    with pytest.raises(Rejected) as failure:
        require_words("card.description", "one two three", cap=2)
    data = failure.value.data
    assert data.code is BUDGET
    assert data.details == {
        "subject": "card.description",
        "unit": "words",
        "cap": 2,
        "measured": 3,
    }
    assert data.message == "card.description is 3 words; cap is 2"


def test_a_value_exactly_at_the_cap_passes_and_reports_its_count() -> None:
    assert require_words("card.description", "one two", cap=2) == 2
    assert require_chars("card.title", "abc", cap=3) == 3
    assert require_tokens("card.comment", "x" * 8, cap=2) == 2
    assert require_count("actor.live_leases", 2, cap=2) == 2


def test_the_token_count_is_the_documented_ceiling() -> None:
    assert count_tokens("x" * 12) == 3
    assert count_tokens("x" * 13) == 4, "a partial token still counts, never rounds down"


def test_an_over_cap_payload_is_refused_whole() -> None:
    """No truncation: the measured count is the whole blob's, and nothing was kept."""

    blob = json.dumps({"verification_results": ["uv run ruff check ."] * 900})
    cap = CAPS.limits.card_payload_tokens
    with pytest.raises(Rejected) as failure:
        require_tokens("attempt.verification_results", blob, cap)
    details = failure.value.data.details
    assert details is not None, "a budget refusal carries its numbers, not prose alone"
    assert details["measured"] == count_tokens(blob) > cap
    assert details["cap"] == cap


def test_a_service_reports_the_settings_cap_not_a_literal(board, capsys) -> None:
    """The card path measures against `limits.title_chars`, whatever its value is."""

    cap = CAPS.limits.title_chars
    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
    ):
        assert main(["--db", board, *argv]) == 0
    code = main(
        [
            "--db",
            board,
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "t" * (cap + 1),
        ]
    )
    assert code == 1, "an over-cap title must not be accepted, whole or otherwise"
    refusal = json.loads(capsys.readouterr().err)
    assert refusal["error"]["code"] == "BUDGET"
    assert refusal["error"]["details"]["cap"] == cap
    assert refusal["error"]["details"]["measured"] == cap + 1
    assert refusal["error"]["message"] == f"card.title is {cap + 1} chars; cap is {cap}"


# The cap on a card's payload is a cap on the text an agent receives, so these
# tests drive the renderer the payload is made of rather than the fields behind
# it (docs/04 amendment: the count is taken over the serialized payload).


def test_a_configured_tokenizer_replaces_the_documented_ceiling(monkeypatch) -> None:
    """`KABANAI_TOKENIZER` names a module whose `encode` is the count (docs/04).

    The fallback is the ceiling of `len / FALLBACK_CHARS_PER_TOKEN`: it rounds the
    *division* up, and that is all it promises. Where a real tokenizer counts more
    tokens than that — one token per word, short words — the heuristic measures low
    against the real model, so a project that needs a bound configures a tokenizer
    (docs/04 amendment records both halves of that claim).
    """

    name = "kabanai_wordtokenizer"
    words = types.SimpleNamespace(encode=lambda value: value.split())
    monkeypatch.setitem(sys.modules, name, words)
    monkeypatch.setenv(TOKENIZER_MODULE_ENV, name)
    assert count_tokens("one two three") == 3, "the configured tokenizer is the count"
    assert count_tokens("a b c d e") == 5
    monkeypatch.delenv(TOKENIZER_MODULE_ENV, raising=False)
    assert count_tokens("one two three") == -(-13 // FALLBACK_CHARS_PER_TOKEN) == 4
    assert count_tokens("a b c d e") == 3, "the division ceiling, below the token count"


def test_the_payload_cap_measures_the_text_the_agent_gets(board, call, monkeypatch) -> None:
    """docs/04 rule 4: the count is over the payload the tool would have returned.

    Every field of this card fits its own cap; only the text `get_card` shows —
    header, section labels, the blockers line — crosses the payload cap, and that
    is the number the refusal quotes. The cap itself comes from settings, moved by
    env rather than written into a service.
    """

    description = " ".join(f"word{i}" for i in range(60))
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    code, body, err = call(
        [
            *_add_card("the payload is wider than its fields"),
            "--docs-notes",
            "measured over the rendered text",
            "--pointer",
            "docs/04-card-spec.md|the cap wording",
            "--acceptance",
            "a1|it renders|test",
            "--verification",
            "uv run pytest -q tests/test_budget_caps.py|the card's own run",
            "--description",
            description,
        ]
    )
    assert code == 0, f"every field is inside its own cap, so the card lands: {err}"
    assert body["key"] == "KBN-1"

    text = asyncio.run(_card_payload("KBN-1"))
    lines = text.splitlines()
    assert lines[0] == "CARD KBN-1 [backlog] domain=code priority=P2 min_level=1"
    assert lines[-1] == "BLOCKERS: none"
    assert {
        "TITLE:",
        "DESCRIPTION:",
        "DOCS:",
        "CONTEXT:",
        "ACCEPTANCE:",
        "VERIFICATION:",
    } <= {line.split(maxsplit=1)[0] for line in lines}
    measured = count_tokens(text)
    field_tokens = count_tokens("the payload is wider than its fields")
    assert measured > count_tokens(description) > field_tokens
    assert measured < CAPS.limits.card_payload_tokens, "the default cap holds this card whole"

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(measured - 1))
    with pytest.raises(Rejected) as failure:
        asyncio.run(_card_payload("KBN-1"))
    assert failure.value.data.code is BUDGET
    assert failure.value.data.details == {
        "subject": "card.payload",
        "unit": "tokens",
        "cap": measured - 1,
        "measured": measured,
    }, "the read quotes the count of the text it refused, not of a truncated one"


def test_an_edit_that_would_make_a_card_unreadable_is_refused(board, call, monkeypatch) -> None:
    """The write side measures the same rendered text, so a card cannot be made unreadable.

    The cap is set just above the card's own payload, so the edit — not the card —
    is what crosses it. Nothing lands partially, so the card still reads whole.
    """

    description = " ".join(f"word{i}" for i in range(20))
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call([*_add_card("short"), "--description", description])[0] == 0
    text = asyncio.run(_card_payload("KBN-1"))
    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(count_tokens(text) + 4))
    with pytest.raises(Rejected) as failure:
        asyncio.run(_edited("KBN-1", "llipox", {"description_en": description + " tail " * 20}))
    assert failure.value.data.code is BUDGET
    details = failure.value.data.details
    assert details is not None, "a budget refusal carries its numbers, not prose alone"
    assert details["subject"] == "card.payload"
    kept = asyncio.run(_card_payload("KBN-1"))
    assert kept == text, "the refused edit left the card readable as it was"


def test_a_refused_create_leaves_no_row_and_no_skipped_number(
    board,
    call,
    refusal_code,
    monkeypatch,
) -> None:
    """One transaction per mutation: a create refused by the cap left nothing behind.

    The number is minted before the cap check inside the same transaction, so
    rollback takes the row, the events row and the `projects.card_seq` bump
    together — the next accepted create gets the number the refused one wanted.
    """

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", "4")
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    add = _add_card("tiny cap")
    code, _, err = call(add)
    assert code == 1, "a payload over the cap is refused, not accepted and then truncated"
    assert refusal_code(err) == "BUDGET"
    assert json.loads(err)["error"]["details"]["cap"] == 4
    assert call(["card", "list", "--project", "kaban"])[1] == [], "no row, no events row, no bump"

    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", "200")
    code, body, err = call(add)
    assert code == 0 and body["key"] == "KBN-1", (
        "the refused create's number is back in play"
    )


def test_the_inlined_debriefs_are_clamped_never_padded(board, call, monkeypatch) -> None:
    """docs/06 `get_card`: default N = `limits.debriefs_in_payload`, a wider request clamped.

    The board holds three debriefed attempts; the window says one. A request of
    three still gets one — the board's own width wins, and nothing is padded —
    while `0` suppresses the section altogether.
    """

    monkeypatch.setenv("KABANAI_LIMITS__DEBRIEFS_IN_PAYLOAD", "1")
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call(_add_card("attempted three times"))[0] == 0
    for stage in ("refinement", "ready"):
        assert call(_make_claimable(stage))[0] == 0
    for round in range(3):
        _, body, err = call(["attempt", "claim", "KBN-1", "--actor", "llipox"])
        assert body.get("attempt"), f"the board stopped handing out attempt ids: {err}"
        note = f"attempt {round + 1} of the same card"
        code, _, err = call(_debrief(str(body["attempt"]), note))
        assert code == 0, f"the board refused a legal debrief: {err}"
        # Nothing moves the card back by hand: docs/02's routing table owns that step,
        # and `too_hard` lands on `ready` in the same transaction as the debrief. A
        # hand move there would be refused (`already in ready`). The next round's claim
        # is what proves the card came back claimable — `ready` is the only stage a
        # claim accepts, so a card left in `in_progress` trips that assert.

    history = call(["attempt", "history", "--card", "KBN-1"])[1]
    assert len(history) == 3, "the card carries three attempts of its own"

    default = asyncio.run(_card_payload("KBN-1"))
    wider = asyncio.run(_card_payload("KBN-1", include_debriefs=3))
    suppressed = asyncio.run(_card_payload("KBN-1", include_debriefs=0))
    marks = default.count("  [")
    assert marks == wider.count("  [") == 1, "clamped to the window, never padded to the request"
    assert "attempt 3 of the same card" in wider, "the window holds the newest debrief"
    assert "PREVIOUS ATTEMPTS" not in suppressed, "0 suppresses the section"


def test_the_debrief_summary_cap_refuses_before_anything_lands(
    board,
    call,
    refusal_code,
    monkeypatch,
) -> None:
    """`limits.debrief_summary_tokens` names the cap, and a refused debrief leaves the lease."""

    monkeypatch.setenv("KABANAI_LIMITS__DEBRIEF_SUMMARY_TOKENS", "4")
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call(_add_card("a debriefed attempt"))[0] == 0
    for stage in ("refinement", "ready"):
        assert call(_make_claimable(stage))[0] == 0
    _, body, err = call(["attempt", "claim", "KBN-1", "--actor", "llipox"])
    assert body.get("attempt"), f"the board stopped handing out attempt ids: {err}"
    attempt = str(body["attempt"])
    refused = "one two three four five"
    code, _, err = call(_debrief(attempt, refused))
    assert code == 1, "an over-cap summary is refused, not shortened to fit"
    assert refusal_code(err) == "BUDGET"
    assert json.loads(err)["error"]["details"] == {
        "subject": "attempt.summary",
        "unit": "tokens",
        "cap": 4,
        "measured": count_tokens(refused),
    }
    code, body, err = call(["attempt", "current", "--project", "kaban", "--actor", "llipox"])
    assert code == 0 and body.get("attempt") == attempt, "the refusal left the lease live"
    code, _, err = call(_debrief(attempt, "one two"))
    assert code == 0, "the same attempt accepts a summary inside the cap"


def test_the_reason_a_caller_states_is_capped_whole_not_trimmed(
    board,
    call,
    refusal_code,
) -> None:
    """docs/06: the `reason` a caller states is prose like any other, so it has a cap.

    Two halves are under test. The width is a rule, not a number this file invented:
    docs/09 calls `limits.reason_chars` the widest prose cap on the board, because its
    job is to stop a runaway dump reaching the feed and not to shorten an explanation —
    a cap that cut a real debrief-sized reason would teach callers to write nothing at
    all. And the refusal is a refusal: the measured length and the cap come back, the
    move leaves the stage where it was, and the undo leaves the link it refused to
    explain. Neither verb keeps half a reason.
    """

    cap = CAPS.limits.reason_chars
    assert cap > CAPS.limits.title_chars, (
        "the reason is the board's widest prose cap by design (docs/09): a cap below the"
        " title's would teach a caller to state no reason at all"
    )

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call(_add_card("a card whose move asks for a runaway reason"))[0] == 0
    assert call(_add_card("the card that blocks it"))[0] == 0
    over, at_cap = "x" * (cap + 1), "y" * cap

    # `move_stage`: the stage machine runs, the cap refuses, one transaction rolls back.
    code, _body, err = call(
        ["card", "move", "KBN-1", "--to", "refinement", "--actor", "llipox", "--reason", over]
    )
    assert code == 1, "an over-cap reason was accepted whole, or trimmed to fit"
    assert refusal_code(err) == "BUDGET"
    assert json.loads(err)["error"]["details"] == {
        "subject": "card.reason",
        "unit": "chars",
        "cap": cap,
        "measured": cap + 1,
    }
    assert call(["card", "show", "KBN-1"])[1]["stage"] == "backlog", (
        "the move whose reason was over the cap moved the card anyway"
    )

    # Exactly at the cap is not over the cap: the wide cap is the point of the setting.
    code, _body, err = call(
        ["card", "move", "KBN-1", "--to", "refinement", "--actor", "llipox", "--reason", at_cap]
    )
    assert code == 0, f"a reason exactly at the cap is a legal explanation: {err}"

    # `unlink_card`: the same subject, the same cap, the other verb that asks for one.
    asyncio.run(_link_blockers())
    assert len(asyncio.run(_links("KBN-1"))) == 1, "the setup link did not land"
    with pytest.raises(Rejected) as failure:
        asyncio.run(_undo(over))
    assert failure.value.data.code is BUDGET
    assert failure.value.data.details == {
        "subject": "card.reason",
        "unit": "chars",
        "cap": cap,
        "measured": cap + 1,
    }
    assert len(asyncio.run(_links("KBN-1"))) == 1, (
        "the refused undo deleted the link it only refused to explain"
    )
    asyncio.run(_undo(at_cap))
    assert asyncio.run(_links("KBN-1")) == [], "the undo whose reason fit the cap was refused too"


# The capacity cap (docs/05-pickup): the same `BUDGET` machinery, measuring live leases
# held by one actor against the `worker.max_concurrent_attempts` that actor resolves to.

#: The cap the first of the two tests below runs at. The shipped default is 1
#: (docs/09-config), and this moves it to two rather than testing at the default: a
#: service that hard-coded "one card at a time" would pass a test that only ever asked
#: for one, and it would report a cap its caller could not reproduce from the settings.
LEASE_CAP = 2

#: The cap the second test runs at, and how many leases a **human** is then allowed to
#: hold over it. The numbers are the test's choice; the rule under test is that the cap
#: never reaches the human and always reaches the agent on the same board.
AGENT_ONE = 1
HUMAN_LEASES = 3


def _to_ready(call, key: str) -> None:
    """The two moves that make one card claimable (docs/02's first two edges)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", "walk"]
        )
        assert code == 0, f"the board refused the walk to {stage}: {err}"


async def _held(actor_ref: str) -> list[str]:
    """The live leases the capacity rule counts, read off the rows it counts."""

    async with readonly() as conn:
        who = await actor_of(conn, actor_ref)
        return [row.card_id for row in await live_for(conn, actor_id=who.id)]


def test_an_agent_at_its_lease_cap_is_offered_nothing_and_a_named_claim_refuses(
    board,
    call,
    refusal_code,
    monkeypatch,
) -> None:
    """docs/05-pickup puts capacity in the **filter**; docs/06 gives a named claim `BUDGET`.

    Both halves are walked in the order the board hands out work, because the two
    answers are not interchangeable and a test that asked only the second one would let
    a service that refuses on capacity instead of filtering pass. `measured == cap` is
    the exclusive question (docs/05 asks for **fewer** live leases than the cap), so a
    cap of two holds two leases and refuses the third — and the card it refused is still
    `ready` with no attempt row, so the refusal refused and did not half-claim.
    """

    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", str(LEASE_CAP))
    assert resolve_system_settings().worker.max_concurrent_attempts == LEASE_CAP, (
        "the setting these tests moved is not the setting the service reads"
    )
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call(["agent", "add", "runner", "--project", "kaban", "--level", "2"])[0] == 0
    for _round in range(LEASE_CAP + 2):
        code, body, err = call(_add_card("a card inside the capacity walk"))
        assert code == 0, f"the board refused a card: {err}"
        _to_ready(call, str(body["key"]))

    offered = []
    for _round in range(LEASE_CAP):
        code, body, err = call(["card", "next", "--project", "kaban", "--actor", "runner"])
        assert code == 0, f"the board stopped offering inside its own cap: {err}"
        offered.append(str(body["key"]))
    assert len(set(offered)) == LEASE_CAP, f"the cap handed out the same card twice: {offered}"
    leases = asyncio.run(_held("runner"))
    assert len(leases) == LEASE_CAP, (
        f"the board holds {leases} live leases for the {LEASE_CAP} picks it answered"
    )

    # Past the cap, a pick: the queue is not dry, the offer is (docs/05-pickup), so the
    # answer is the same `NO_TASK` an empty queue gets — there is no card to refuse.
    spare = f"KBN-{LEASE_CAP + 1}"
    code, _body, err = call(["card", "next", "--project", "kaban", "--actor", "runner"])
    assert code == 1, "an agent at its cap was handed a card anyway"
    assert refusal_code(err) == "NO_TASK", (
        f"the capped pick answered {refusal_code(err)!r}; capacity filters the offer, and a "
        "pick that named no card has nothing to refuse with numbers"
    )
    assert call(["card", "show", spare])[1]["stage"] == "ready", (
        "the offer came back empty because the queue had run dry, not because of the cap"
    )

    # Past the cap, a **named** claim: same capacity, now a refusal the caller can read.
    code, _body, err = call(["attempt", "claim", spare, "--actor", "runner"])
    assert code == 1, "a claim past the cap was accepted"
    assert refusal_code(err) == "BUDGET", "the named claim answered something with no numbers"
    assert json.loads(err)["error"]["details"] == {
        "subject": "actor.live_leases",
        "unit": "count",
        "cap": LEASE_CAP,
        "measured": LEASE_CAP,
    }, "measured is the leases held, not the leases wanted"
    assert call(["card", "show", spare])[1]["stage"] == "ready", "the refusal claimed the card"
    assert call(["attempt", "history", "--card", spare])[1] == [], (
        "the refusal wrote an attempt row for the card it refused"
    )
    assert len(asyncio.run(_held("runner"))) == LEASE_CAP, (
        "the board holds leases the refusal never admitted to counting"
    )


def test_the_lease_cap_never_asks_a_human_and_still_asks_an_agent(
    board,
    call,
    refusal_code,
    monkeypatch,
) -> None:
    """docs/09-config: the cap belongs to agents, so `None` for a human is not a number.

    The board is held at one concurrent attempt, and a human walks past it three times —
    the escalation layer the humans are is expected to hold several cards at once, and a
    default invented for them would refuse a person for a limit no doc names. The agent on
    the **same** board is then capped at one, which is what keeps the first half from being
    read as "this board has no cap right now": the capacity is live, it just belongs to the
    agent, and one actor's exempt leases do not consume the other's room.
    """

    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", str(AGENT_ONE))
    assert resolve_system_settings().worker.max_concurrent_attempts == AGENT_ONE
    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call(["agent", "add", "runner", "--project", "kaban", "--level", "2"])[0] == 0
    for _round in range(HUMAN_LEASES + 2):
        code, body, err = call(_add_card("a card the human can hold"))
        assert code == 0, f"the board refused a card: {err}"
        _to_ready(call, str(body["key"]))

    for _round in range(HUMAN_LEASES):
        code, _body, err = call(["card", "next", "--project", "kaban", "--actor", "llipox"])
        assert code == 0, (
            f"the board asked the capacity question of a human: {err}"
        )
    assert len(asyncio.run(_held("llipox"))) == HUMAN_LEASES, (
        "the human's leases over the cap did not land, so the assert above proves nothing"
    )

    # The same board, an agent: one lease, and the next pick is refused by capacity while
    # a `ready` card is still sitting on the queue.
    code, _body, err = call(["card", "next", "--project", "kaban", "--actor", "runner"])
    assert code == 0, f"the agent was refused before it held anything: {err}"
    assert len(asyncio.run(_held("runner"))) == AGENT_ONE, "the agent's first lease is not live"
    code, _body, err = call(["card", "next", "--project", "kaban", "--actor", "runner"])
    assert code == 1, "the agent took a second lease over its cap"
    assert refusal_code(err) == "NO_TASK", (
        f"the capped pick answered {refusal_code(err)!r} on a board a human had just "
        "walked past its cap on"
    )
    queue = call(["card", "list", "--project", "kaban", "--stage", "ready"])[1]
    assert queue, "the agent's cap was proven against a queue that was already empty"
