"""`card_branches` — the branch <-> card ledger (docs/03, docs/07-git).

Row state is REPORTED by an actor (agent or wrapper) and never probed: the
server holds no clone, so nothing here asks a repository what a branch points
at. The CHECK values of docs/03 are mirrored as the set below.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Table, Text

from ...core.schema import schema_metadata

CARD_BRANCHES = Table(
    "card_branches",
    schema_metadata(),
    Column(
        "card_id",
        Text,
        ForeignKey("cards.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("branch", Text, primary_key=True),
    Column("base", Text, nullable=False, server_default="main"),
    Column("status", Text, nullable=False, server_default="open"),
    Column("head_sha", Text, nullable=True),
    Column("reported_at", Text, nullable=True),
)

BRANCH_STATUSES: frozenset[str] = frozenset({"open", "pushed", "merged", "abandoned"})


class BranchRow(BaseModel):
    card_id: str
    branch: str
    base: str = "main"
    status: str = "open"
    head_sha: str | None = None
    reported_at: str | None = None
