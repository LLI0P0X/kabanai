"""`workspaces`, `projects` tables and their row shapes (docs/03)."""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, Table, Text

from ...core.schema import schema_metadata

WORKSPACES = Table(
    "workspaces",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
)

PROJECTS = Table(
    "projects",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column(
        "workspace_id",
        Text,
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("name", Text, nullable=False),
    Column("prefix", Text, nullable=False, unique=True),
    Column("card_seq", Integer, nullable=False, server_default="0"),
    Column("settings", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
)


class WorkspaceRow(BaseModel):
    id: str
    name: str


class ProjectRow(BaseModel):
    id: str
    workspace_id: str
    name: str
    prefix: str
    card_seq: int
    settings: str
    created_at: str
