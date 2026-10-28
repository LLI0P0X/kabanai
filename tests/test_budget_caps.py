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
"""

import asyncio
import json
import sys
import types

import pytest
from kabanai.cli import main
from kabanai.core.config import ProjectSettings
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
from kabanai.modules.cards.service import payload, update

CAPS = ProjectSettings()  # the defaults every board starts from

#: The CLI caller runs its own event loop, so these tests stay synchronous and
#: read the board through `asyncio.run` around a helper (the pattern tests/
#: test_migrations.py uses): `asyncio.run` cannot nest inside a running loop.
#: `update_card` exists only as a service — the CLI has no field-edit verb, and
#: the REST surface is read-only until M3 (docs/06).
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
