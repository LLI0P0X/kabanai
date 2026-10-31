"""0001 — the whole docs/03 DDL, in the first revision (docs/10 M0).

Every clause below is the text of docs/03-data-model.md, in the documented
order: 14 tables with the multi-user / multi-project columns (`workspaces`,
`projects`, `actors`, `humans`, `agents`, `project_members`, `api_tokens`), the
external job queue (`translation_jobs`), the branch ledger (`card_branches`),
the event bus (`events`, `INTEGER PRIMARY KEY AUTOINCREMENT`) and the six
query indexes docs/03 names (`idx_events_project`, `idx_events_card`, `idx_cards_queue`,
`idx_cards_assignee`, `idx_attempts_card`, `idx_links_to`). Nothing is "added later" —
a later revision that adds a column to a table this one could have carried is a defect.

Downgrade drops tables newest-first so the foreign-key graph unwinds cleanly;
`PRAGMA journal_mode = WAL` is a property of the file, not of the schema, so
`downgrade` leaves it set (docs/03 asks for WAL for as long as the file exists).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The one ```sql fence of docs/03-data-model.md, verbatim: same order, same
# text, one statement per entry — a test compares this tuple against the docs.
DDL: tuple[str, ...] = (
    "PRAGMA journal_mode = WAL;",
    "PRAGMA foreign_keys = ON;",
    """
CREATE TABLE workspaces (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL
);
""",
    """
CREATE TABLE projects (
  id         TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL REFERENCES workspaces(id),
  name       TEXT NOT NULL,
  prefix     TEXT NOT NULL UNIQUE,           -- card key prefix, e.g. KBN
  card_seq   INTEGER NOT NULL DEFAULT 0,     -- per-project counter, bumped in-transaction
  settings   TEXT NOT NULL DEFAULT '{}',     -- see 09 for keys
  created_at TEXT NOT NULL
);
""",
    """
CREATE TABLE actors (
  id   TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('human','agent')),
  name TEXT NOT NULL UNIQUE
);
""",
    """
CREATE TABLE humans (
  actor_id     TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE,
  email        TEXT UNIQUE,
  auth_hash    TEXT,          -- reserved: login exists in schema, not in UI yet
  default_lang TEXT NOT NULL DEFAULT 'en'
);
""",
    """
CREATE TABLE agents (
  actor_id     TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE,
  level        INTEGER NOT NULL DEFAULT 1,   -- project_members.level overrides this
  model        TEXT,
  driver       TEXT NOT NULL DEFAULT 'claude-code',
                                             -- 'claude-code' | 'custom:<path>' (05-session-driver)
  config       TEXT NOT NULL DEFAULT '{}',   -- static runner/driver config snapshot
  status       TEXT NOT NULL DEFAULT 'idle'
               CHECK (status IN ('idle','working','paused','offline')),
  last_seen_at TEXT
);
""",
    """
CREATE TABLE project_members (
  project_id TEXT NOT NULL REFERENCES projects(id),
  actor_id   TEXT NOT NULL REFERENCES actors(id),
  role       TEXT NOT NULL DEFAULT 'member'
             CHECK (role IN ('owner','maintainer','member','viewer')),
  level      INTEGER,                        -- per-project override of agent.level
  domains    TEXT NOT NULL DEFAULT '[]',     -- restricted domains; [] = all
  PRIMARY KEY (project_id, actor_id)
);
""",
    """
CREATE TABLE cards (
  id         TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  number     INTEGER NOT NULL,               -- assigned together with projects.card_seq bump
  key        TEXT NOT NULL,                  -- 'KBN-42', stable, display + cross-ref
  stage      TEXT NOT NULL DEFAULT 'backlog'
             CHECK (stage IN ('backlog','refinement','ready','in_progress',
                              'review_queue','in_review','done')),
  priority   INTEGER NOT NULL DEFAULT 2,     -- 0=P0 critical .. 3=P3
  min_level  INTEGER NOT NULL DEFAULT 1,
  domain     TEXT NOT NULL DEFAULT 'code',   -- code|devops|docs|research|infra (open set)
  labels     TEXT NOT NULL DEFAULT '[]',     -- JSON array of strings
  flags      TEXT NOT NULL DEFAULT '{}',     -- JSON: {"needs_human":bool,"risk":"low|medium|high",
                                             --        "suggest_split":bool}
  title_en   TEXT NOT NULL,
  description_en TEXT NOT NULL DEFAULT '',
  i18n       TEXT NOT NULL DEFAULT '{}',     -- {lang:{title,description,src_hash,translated_at}}
  acceptance TEXT NOT NULL DEFAULT '[]',     -- [{id,text,verify}] — 04-card-spec
  verification TEXT NOT NULL DEFAULT '[]',   -- [{cmd, note}]
  context_pointers TEXT NOT NULL DEFAULT '[]', -- [{path,note}]
  docs_notes TEXT,                            -- refinement output: where/how to work
  branch     TEXT,                           -- primary branch (07-git)
  canonical_hash TEXT,                       -- sha256(title_en+description_en), i18n staleness
  assignee_actor_id TEXT REFERENCES actors(id), -- mirrors live lease, UI convenience only
  created_by TEXT NOT NULL REFERENCES actors(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (project_id, number),
  UNIQUE (key)
);
""",
    """
CREATE TABLE card_links (
  from_card TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  to_card   TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  type      TEXT NOT NULL CHECK (type IN ('blocked_by','parent','relates','split_from')),
  PRIMARY KEY (from_card, to_card, type)
);
""",
    """
CREATE TABLE attempts (
  id         TEXT PRIMARY KEY,
  card_id    TEXT NOT NULL REFERENCES cards(id),
  actor_id   TEXT NOT NULL REFERENCES actors(id),
  stage_from TEXT NOT NULL,                  -- stage at claim time (audit trail)
  status     TEXT NOT NULL DEFAULT 'leased'  -- leased → completed|failed|expired|abandoned
             CHECK (status IN ('leased','completed','failed','abandoned','expired')),
  outcome    TEXT CHECK (outcome IN ('success','partial','failure')),
  failure_class TEXT
             CHECK (failure_class IN ('spec_unclear','too_hard','test_fail','env',
                                      'access','timeout','other')),
  summary    TEXT,                           -- debrief, cap via limits.* (04, 09-config)
  suggestion TEXT,                           -- debrief "what should have been done" (04)
  verification_results TEXT NOT NULL DEFAULT '[]',
                                             -- [{cmd,ok,output_ref}] as REPORTED (06, 07-gate):
                                             --  the shape of each item is read by the attempts
                                             --  service before the row closes (06-conventions),
                                             --  cmd and output_ref non-empty strings, ok boolean
  pointers   TEXT NOT NULL DEFAULT '{}',     -- {branch,commits:[],transcript,files:[],stash:[]}
  usage      TEXT NOT NULL DEFAULT '{}',     -- {input_tokens,output_tokens,cost_usd,seconds}
  lease_expires_at TEXT NOT NULL,
  heartbeat_at     TEXT,
  started_at TEXT NOT NULL,
  ended_at   TEXT
);
""",
    """
CREATE TABLE card_branches (                  -- branch <-> card ledger, 07-git
                                              -- state is REPORTED (agent or wrapper), never probed
  card_id  TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  branch   TEXT NOT NULL,
  base     TEXT NOT NULL DEFAULT 'main',
  status   TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','pushed','merged','abandoned')),
  head_sha TEXT,                              -- as reported
  reported_at TEXT,
  PRIMARY KEY (card_id, branch)
);
""",
    """
CREATE TABLE translation_jobs (               -- queue claimed by the external
                                              -- translation service (09)
  id         TEXT PRIMARY KEY,
  card_id    TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  lang       TEXT NOT NULL,
  src_hash   TEXT NOT NULL,                  -- idempotency key (card, lang, src_hash)
  status     TEXT NOT NULL DEFAULT 'queued'
             CHECK (status IN ('queued','leased','done','failed')),
  lease_expires_at TEXT,
  attempts   INTEGER NOT NULL DEFAULT 0,     -- retried until translation.max_attempts (09)
  error      TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (card_id, lang, src_hash)
);
""",
    """
CREATE TABLE skills (
  id         TEXT PRIMARY KEY,
  project_id TEXT REFERENCES projects(id),   -- NULL = workspace-shared skill
  name       TEXT NOT NULL,
  version    INTEGER NOT NULL DEFAULT 1,
  content    TEXT NOT NULL,                  -- SKILL.md body
  sha        TEXT NOT NULL,                  -- content hash, workers sync by it
  UNIQUE (project_id, name)
);
""",
    """
CREATE TABLE events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  type       TEXT NOT NULL,                  -- card.moved, card.flagged, attempt.started,
                                             -- attempt.debriefed, review.done, comment.added, ...
  card_id    TEXT,
  attempt_id TEXT,
  actor_id   TEXT,
  payload    TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
""",
    "CREATE INDEX idx_events_project ON events (project_id, id);  -- SSE cursor = events.id",
    "CREATE INDEX idx_events_card    ON events (card_id, id);",
    """
CREATE TABLE api_tokens (
  id             TEXT PRIMARY KEY,
  actor_id       TEXT NOT NULL REFERENCES actors(id),
  token_hash     TEXT NOT NULL,              -- sha256 of the raw token; raw shown once
  project_scopes TEXT NOT NULL DEFAULT '[]', -- JSON array of scopes,
                                             -- each naming something: "project:<id>"
                                             -- for board tools, "jobs:<kind>"
                                             -- for job services (06)
  created_at     TEXT NOT NULL,
  expires_at     TEXT,
  revoked_at     TEXT
);
""",
    "CREATE INDEX idx_cards_queue   ON cards (project_id, stage, priority, min_level);",
    "CREATE INDEX idx_cards_assignee ON cards (assignee_actor_id);",
    "CREATE INDEX idx_attempts_card  ON attempts (card_id, started_at);",
    "CREATE INDEX idx_links_to       ON card_links (to_card, type);",
)

#: newest-created first, so the foreign-key graph unwinds without a dangling FK.
TABLES: tuple[str, ...] = (
    "api_tokens",
    "events",
    "skills",
    "translation_jobs",
    "card_branches",
    "attempts",
    "card_links",
    "cards",
    "project_members",
    "agents",
    "humans",
    "actors",
    "projects",
    "workspaces",
)


def _inline_param_escape(clause: str) -> str:
    """Backslash-escape `:name` sequences inside the docs' `--` comments.

    SQLAlchemy compiles a raw string statement and reads `:bool` as a bind
    parameter, which the docs' comment text (`{"needs_human":bool,...}`) trips.
    Every colon in the docs/03 DDL lives inside a `--` comment, so escaping the
    comment halves keeps the SQL that runs identical to the documented SQL.
    """

    return "".join(
        f"{head}{sep}{tail.replace(':', '\\:')}" if sep else line
        for line in clause.splitlines(keepends=True)
        for head, sep, tail in [line.partition("--")]
    )


def upgrade() -> None:
    for clause in DDL:
        op.execute(_inline_param_escape(clause))


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE {table};")
