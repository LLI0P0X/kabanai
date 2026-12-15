"""`cards` and `card_links` tables and their row shapes (docs/03, docs/04).

The CHECK constraints of docs/03 are enforced where the schema is written (the
Alembic revision) and re-checked where values are written (this module's
services, through the sets below), so a value that no CHECK would accept never
reaches a table.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, Table, Text

from ...core.schema import schema_metadata

CARDS = Table(
    "cards",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column(
        "project_id",
        Text,
        ForeignKey("projects.id"),
        nullable=False,
    ),
    Column("number", Integer, nullable=False),
    Column("key", Text, nullable=False),
    Column("stage", Text, nullable=False, server_default="backlog"),
    Column("priority", Integer, nullable=False, server_default="2"),
    Column("min_level", Integer, nullable=False, server_default="1"),
    Column("domain", Text, nullable=False, server_default="code"),
    Column("labels", Text, nullable=False, server_default="[]"),
    Column("flags", Text, nullable=False, server_default="{}"),
    Column("title_en", Text, nullable=False),
    Column("description_en", Text, nullable=False, server_default=""),
    Column("i18n", Text, nullable=False, server_default="{}"),
    Column("acceptance", Text, nullable=False, server_default="[]"),
    Column("verification", Text, nullable=False, server_default="[]"),
    Column("context_pointers", Text, nullable=False, server_default="[]"),
    Column("docs_notes", Text, nullable=True),
    Column("branch", Text, nullable=True),
    Column("canonical_hash", Text, nullable=True),
    Column(
        "assignee_actor_id",
        Text,
        ForeignKey("actors.id"),
        nullable=True,
    ),
    Column(
        "created_by",
        Text,
        ForeignKey("actors.id"),
        nullable=False,
    ),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

CARD_LINKS = Table(
    "card_links",
    schema_metadata(),
    Column(
        "from_card",
        Text,
        ForeignKey("cards.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "to_card",
        Text,
        ForeignKey("cards.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("type", Text, primary_key=True),
)

STAGES: frozenset[str] = frozenset(
    {
        "backlog",
        "refinement",
        "ready",
        "in_progress",
        "review_queue",
        "in_review",
        "done",
    }
)
PRIORITY_MIN = 0
PRIORITY_MAX = 3
# Schema defaults, named so no service module holds a literal for them; each
# mirrors a `server_default` of the docs/03 DDL, and a project settings key
# (where one exists) overrides it.
PRIORITY_DEFAULT = 2
MIN_LEVEL_DEFAULT = 1
STAGE_DEFAULT = "backlog"
LINK_TYPES: frozenset[str] = frozenset({"blocked_by", "parent", "relates", "split_from"})
#: docs/06's `unlink_card` row and docs/02-rules name one type in the signature
#: (`{card_key, type: blocked_by, to_card_key, reason}`), and `blocked_by` is the only
#: link the board derives a stage from — the row the `env` failure class writes without
#: asking anyone, and the undo docs/10 owes in the same milestone. The other three types
#: are written by machinery docs/10 puts at M2 — `split_card` (still declared) would
#: write `split_from`, and `create_subtask` (built, KBN-74) writes `parent` — and no row
#: of this build names their undo yet: `unlink_card` refuses them rather than offering a
#: delete for a link no undo reaches.
UNLINK_TYPES: frozenset[str] = frozenset({"blocked_by"})
FLAG_KEYS: frozenset[str] = frozenset({"needs_human", "risk", "suggest_split"})
RISK_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})
FLAG_VALUE_KEYS: frozenset[str] = FLAG_KEYS | {"blocked_by"}
#: docs/04's `spike`: research, needs no branch, its output is a comment or a document.
#: The `done` gate reads the label instead of demanding a merged branch row (docs/02).
SPIKE_LABEL = "spike"


class CardRow(BaseModel):
    id: str
    project_id: str
    number: int
    key: str
    stage: str = "backlog"
    priority: int = 2
    min_level: int = 1
    domain: str = "code"
    labels: str = "[]"
    flags: str = "{}"
    title_en: str
    description_en: str = ""
    i18n: str = "{}"
    acceptance: str = "[]"
    verification: str = "[]"
    context_pointers: str = "[]"
    docs_notes: str | None = None
    branch: str | None = None
    canonical_hash: str | None = None
    assignee_actor_id: str | None = None
    created_by: str
    created_at: str
    updated_at: str


class LinkRow(BaseModel):
    from_card: str
    to_card: str
    type: str
