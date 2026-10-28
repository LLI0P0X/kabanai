"""Budgets measure, compare and refuse; nothing truncates (docs/04, docs/09).

A violation carries the measured count and the cap so the producer can compress
and resend. These tests take the caps from the settings model, which is what
pins the "no magic numbers" rule: a service that hard-coded 80 would report a
cap these tests could not reproduce.
"""

import json

import pytest
from kabanai.cli import main
from kabanai.core.config import ProjectSettings
from kabanai.core.errors import BUDGET, Rejected
from kabanai.core.limits import (
    count_tokens,
    require_chars,
    require_count,
    require_tokens,
    require_words,
)

CAPS = ProjectSettings()  # the defaults every board starts from


def test_a_violation_quotes_both_numbers() -> None:
    with pytest.raises(Rejected) as failure:
        require_words("card.description", "one two three", cap=2)
    data = failure.value.data
    assert data.code is BUDGET
    assert data.details == {"subject": "card.description", "unit": "words", "cap": 2, "measured": 3}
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
