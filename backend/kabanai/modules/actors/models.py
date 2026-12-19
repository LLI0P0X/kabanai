"""`actors`, `humans`, `agents`, `project_members`, `api_tokens` (docs/03).

Everything that acts is an actor: no `user_id` / `agent_id` split columns
anywhere (docs/03, rule 2). Levels gate agents, roles gate humans (docs/05).
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, Table, Text

from ...core.schema import schema_metadata

ACTORS = Table(
    "actors",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column(
        "kind",
        Text,
        nullable=False,
    ),
    Column("name", Text, nullable=False, unique=True),
)

HUMANS = Table(
    "humans",
    schema_metadata(),
    Column(
        "actor_id",
        Text,
        ForeignKey("actors.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("email", Text, nullable=True, unique=True),
    Column("auth_hash", Text, nullable=True),
    Column("default_lang", Text, nullable=False, server_default="en"),
)

AGENTS = Table(
    "agents",
    schema_metadata(),
    Column(
        "actor_id",
        Text,
        ForeignKey("actors.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("level", Integer, nullable=False, server_default="1"),
    Column("model", Text, nullable=True),
    Column("driver", Text, nullable=False, server_default="claude-code"),
    Column("config", Text, nullable=False, server_default="{}"),
    Column("status", Text, nullable=False, server_default="idle"),
    Column("last_seen_at", Text, nullable=True),
)

PROJECT_MEMBERS = Table(
    "project_members",
    schema_metadata(),
    Column(
        "project_id",
        Text,
        ForeignKey("projects.id"),
        primary_key=True,
    ),
    Column(
        "actor_id",
        Text,
        ForeignKey("actors.id"),
        primary_key=True,
    ),
    Column("role", Text, nullable=False, server_default="member"),
    Column("level", Integer, nullable=True),
    Column("domains", Text, nullable=False, server_default="[]"),
)

API_TOKENS = Table(
    "api_tokens",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column(
        "actor_id",
        Text,
        ForeignKey("actors.id"),
        nullable=False,
    ),
    Column("token_hash", Text, nullable=False),
    Column("project_scopes", Text, nullable=False, server_default="[]"),
    Column("created_at", Text, nullable=False),
    Column("expires_at", Text, nullable=True),
    Column("revoked_at", Text, nullable=True),
)

ACTOR_KINDS: frozenset[str] = frozenset({"human", "agent"})
MEMBER_ROLES: frozenset[str] = frozenset({"owner", "maintainer", "member", "viewer"})
AGENT_STATUSES: frozenset[str] = frozenset({"idle", "working", "paused", "offline"})

#: The schema default of `humans.default_lang` (docs/03 DDL, `server_default
#: "en"`), named so no service module holds a literal for it — the
#: `cards/models.py` precedent for schema defaults. The board read side
#: (`cards.service.board_rows`, KBN-82) reads it for a bearer that carries no
#: humans row: an agent has no viewing language, and the badge falls to the
#: default the column itself declares rather than to one invented here.
DEFAULT_LANG = "en"


class ActorRow(BaseModel):
    id: str
    kind: str
    name: str


class HumanRow(BaseModel):
    actor_id: str
    email: str | None = None
    auth_hash: str | None = None
    default_lang: str = DEFAULT_LANG


class AgentRow(BaseModel):
    actor_id: str
    level: int = 1
    model: str | None = None
    driver: str = "claude-code"
    config: str = "{}"
    status: str = "idle"
    last_seen_at: str | None = None


class MemberRow(BaseModel):
    project_id: str
    actor_id: str
    role: str = "member"
    level: int | None = None
    domains: str = "[]"


class TokenRow(BaseModel):
    id: str
    actor_id: str
    token_hash: str
    project_scopes: str = "[]"
    created_at: str
    expires_at: str | None = None
    revoked_at: str | None = None
