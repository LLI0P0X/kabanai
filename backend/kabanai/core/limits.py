"""Budget enforcement: measure, compare, refuse (docs/09-config enforcement).

Over-cap text is a `BUDGET` rejection carrying the measured count and the cap
so the producer can compress and resend. Nothing here truncates.

Token counting: the exact tokenizer of the executing model when one is
importable, otherwise the documented `chars / 4` heuristic. Budgets are
operational guardrails, not billing.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Mapping

from pydantic import BaseModel

from .errors import BUDGET, reject

TOKENIZER_MODULE_ENV = "KABANAI_TOKENIZER"
TOKENIZER_ENCODE_ATTR = "encode"
FALLBACK_CHARS_PER_TOKEN = 4


def tokenizer() -> Callable[[str], int] | None:
    """Exact tokenizer from the module named by KABANAI_TOKENIZER, if any."""

    name = os.environ.get(TOKENIZER_MODULE_ENV)
    if not name:
        return None
    module = importlib.import_module(name)
    encode = getattr(module, TOKENIZER_ENCODE_ATTR, None)
    if encode is None:
        return None
    return lambda value: len(encode(value))


def count_tokens(value: str) -> int:
    exact = tokenizer()
    if exact is not None:
        return exact(value)
    return -(-len(value) // FALLBACK_CHARS_PER_TOKEN)


def word_count(value: str) -> int:
    return len(value.split())


class BudgetCheck(BaseModel):
    """A named cap plus what was actually measured."""

    subject: str
    unit: str
    cap: int
    measured: int

    def over(self) -> bool:
        return self.measured > self.cap


def require(budget: BudgetCheck) -> None:
    """Refuse with BUDGET, never truncate."""

    if not budget.over():
        return
    details: Mapping[str, object] = {
        "subject": budget.subject,
        "unit": budget.unit,
        "cap": budget.cap,
        "measured": budget.measured,
    }
    raise reject(
        BUDGET,
        f"{budget.subject} is {budget.measured} {budget.unit}; cap is {budget.cap}",
        details=details,
    )


def require_tokens(subject: str, value: str, cap: int) -> int:
    """Token cap on a text value; returns the measured count."""

    measured = count_tokens(value)
    require(BudgetCheck(subject=subject, unit="tokens", cap=cap, measured=measured))
    return measured


def require_count(subject: str, value: int, cap: int) -> int:
    """Cap on an already-measured count (live leases, payload items)."""

    require(BudgetCheck(subject=subject, unit="count", cap=cap, measured=value))
    return value


def require_words(subject: str, value: str, cap: int) -> int:
    measured = word_count(value)
    require(BudgetCheck(subject=subject, unit="words", cap=cap, measured=measured))
    return measured


def require_chars(subject: str, value: str, cap: int) -> int:
    measured = len(value)
    require(BudgetCheck(subject=subject, unit="chars", cap=cap, measured=measured))
    return measured
