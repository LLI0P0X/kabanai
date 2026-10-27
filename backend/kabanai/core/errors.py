"""Structured rejections (docs/06-conventions).

Every refusal carries a code, a human-readable message, the legal set where
one applies, and measured-vs-cap numbers for budget violations. Nothing is
ever silently truncated.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class RejectionCode(StrEnum):
    """The refusal codes of docs/06 plus the ones this build had to add.

    Docs listed: NO_TASK, ALREADY_CLAIMED, ILLEGAL_MOVE, LEVEL_REQUIRED,
    NOT_LEASE_HOLDER, STALE_LEASE, UNKNOWN_CARD, BUDGET, NOT_IMPLEMENTED.
    Added (docs/06 has no name for them): UNKNOWN_ATTEMPT, UNKNOWN_TOKEN,
    UNKNOWN_PROJECT, UNKNOWN_ACTOR, ROLE_REQUIRED, SCOPE_DENIED, CONFLICT.
    """

    NO_TASK = "NO_TASK"
    ALREADY_CLAIMED = "ALREADY_CLAIMED"
    ILLEGAL_MOVE = "ILLEGAL_MOVE"
    LEVEL_REQUIRED = "LEVEL_REQUIRED"
    NOT_LEASE_HOLDER = "NOT_LEASE_HOLDER"
    STALE_LEASE = "STALE_LEASE"
    UNKNOWN_CARD = "UNKNOWN_CARD"
    UNKNOWN_ATTEMPT = "UNKNOWN_ATTEMPT"
    BUDGET = "BUDGET"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    UNKNOWN_TOKEN = "UNKNOWN_TOKEN"
    UNKNOWN_PROJECT = "UNKNOWN_PROJECT"
    UNKNOWN_ACTOR = "UNKNOWN_ACTOR"
    ROLE_REQUIRED = "ROLE_REQUIRED"
    SCOPE_DENIED = "SCOPE_DENIED"
    CONFLICT = "CONFLICT"


# One name per code: services pass these to `reject`, never a string literal.
NO_TASK = RejectionCode.NO_TASK
ALREADY_CLAIMED = RejectionCode.ALREADY_CLAIMED
ILLEGAL_MOVE = RejectionCode.ILLEGAL_MOVE
LEVEL_REQUIRED = RejectionCode.LEVEL_REQUIRED
NOT_LEASE_HOLDER = RejectionCode.NOT_LEASE_HOLDER
STALE_LEASE = RejectionCode.STALE_LEASE
UNKNOWN_CARD = RejectionCode.UNKNOWN_CARD
UNKNOWN_ATTEMPT = RejectionCode.UNKNOWN_ATTEMPT
BUDGET = RejectionCode.BUDGET
NOT_IMPLEMENTED = RejectionCode.NOT_IMPLEMENTED
UNKNOWN_TOKEN = RejectionCode.UNKNOWN_TOKEN
UNKNOWN_PROJECT = RejectionCode.UNKNOWN_PROJECT
UNKNOWN_ACTOR = RejectionCode.UNKNOWN_ACTOR
ROLE_REQUIRED = RejectionCode.ROLE_REQUIRED
SCOPE_DENIED = RejectionCode.SCOPE_DENIED
CONFLICT = RejectionCode.CONFLICT


class RejectionData(BaseModel):
    """Payload of a refusal; transports render it verbatim."""

    code: RejectionCode
    message: str
    legal: Sequence[str] | None = None
    details: Mapping[str, Any] | None = None


class Rejected(Exception):
    """Raised by services; transports turn it into a structured refusal."""

    def __init__(self, data: RejectionData) -> None:
        super().__init__(data.message)
        self.data = data


def reject(
    code: RejectionCode,
    message: str,
    *,
    legal: Sequence[str] | None = None,
    details: Mapping[str, Any] | None = None,
) -> Rejected:
    return Rejected(
        RejectionData(
            code=code,
            message=message,
            legal=list(legal) if legal is not None else None,
            details=details,
        )
    )


def refusal(exc: Rejected) -> dict:
    """The docs/06 wire shape: `{"error": {code, message, legal?, details?}}`.

    Every transport renders a refusal through this — CLI stderr, REST body, MCP
    tool result — so an agent sees one structure whichever door it came through.
    """

    return {"error": exc.data.model_dump(mode="json", exclude_none=True)}
