"""The `skills` table and its row shape (docs/03).

`project_id` NULL is a workspace-shared skill; the unique pair is
`(project_id, name)` — and a NULL project id does not collide with itself, so
a shared row and a project's own may carry one name (the wrapper's sync duty
resolves the collision last-wins, KBN-78). The DDL lives in the migration;
this table is the query shape the module's `repo.py` reads and writes.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, Table, Text

from ...core.schema import schema_metadata

SKILLS = Table(
    "skills",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column("project_id", Text, ForeignKey("projects.id"), nullable=True),
    Column("name", Text, nullable=False),
    Column("version", Integer, nullable=False, server_default="1"),
    Column("content", Text, nullable=False),
    Column("sha", Text, nullable=False),
)


class SkillRow(BaseModel):
    id: str
    project_id: str | None
    name: str
    version: int
    content: str
    sha: str