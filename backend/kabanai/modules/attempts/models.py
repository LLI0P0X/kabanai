"""`attempts` table and its row shape (docs/03, docs/02).

`status` is about the row's life; `outcome` is the debrief verdict (docs/03-notes
lists both vocabularies). The CHECK constraints live in the Alembic revision;
the sets below let the services refuse the same values before a row is written.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Table, Text

from ...core.schema import schema_metadata

ATTEMPTS = Table(
    "attempts",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column(
        "card_id",
        Text,
        ForeignKey("cards.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "actor_id",
        Text,
        ForeignKey("actors.id"),
        nullable=False,
    ),
    Column("stage_from", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="leased"),
    Column("outcome", Text, nullable=True),
    Column("failure_class", Text, nullable=True),
    Column("summary", Text, nullable=True),
    Column("suggestion", Text, nullable=True),
    Column("verification_results", Text, nullable=False, server_default="[]"),
    Column("pointers", Text, nullable=False, server_default="{}"),
    Column("usage", Text, nullable=False, server_default="{}"),
    Column("lease_expires_at", Text, nullable=False),
    Column("heartbeat_at", Text, nullable=True),
    Column("started_at", Text, nullable=False),
    Column("ended_at", Text, nullable=True),
)

ATTEMPT_STATUSES: frozenset[str] = frozenset(
    {"leased", "completed", "failed", "abandoned", "expired"}
)
OUTCOMES: frozenset[str] = frozenset({"success", "partial", "failure"})
FAILURE_CLASSES: frozenset[str] = frozenset(
    {"spec_unclear", "too_hard", "test_fail", "env", "access", "timeout", "other"}
)
# docs/03-notes: a failure that closed the row without a verdict still counts.
COUNTED_STATUSES: frozenset[str] = frozenset({"failed", "expired", "abandoned"})
COUNTED_OUTCOMES: frozenset[str] = frozenset({"failure", "partial"})


class AttemptRow(BaseModel):
    id: str
    card_id: str
    actor_id: str
    stage_from: str
    status: str = "leased"
    outcome: str | None = None
    failure_class: str | None = None
    summary: str | None = None
    suggestion: str | None = None
    verification_results: str = "[]"
    pointers: str = "{}"
    usage: str = "{}"
    lease_expires_at: str
    heartbeat_at: str | None = None
    started_at: str
    ended_at: str | None = None
