# 03. Data model

SQLite (WAL). Design rules that must survive future changes even while the
corresponding features are unimplemented:

1. Every top-level entity carries `project_id`. Non-negotiable.
2. Everything that acts is an **actor** (`human` or `agent`). No `user_id`
   / `agent_id` split columns anywhere in action tables.
3. IDs are ULIDs (TEXT). Timestamps are ISO-8601 UTC TEXT. JSON values are
   TEXT columns — SQLite has no jsonb; use `json_extract` in queries.
4. `events` is append-only and is the source for the SSE feed and audit.
5. Multi-user / auth fields exist now (`auth_hash`, tokens) but stay NULL —
   the interactive auth UI is deliberately postponed.

```
workspace ─< project ─< card ─< attempt
                │          └─< card_links >─ card
                ├─< project_members >─ actor ── humans / agents
                ├─< skill (project or shared)
                └─< translation_jobs
        actor ─< api_token
        events ──(project_id, card_id?, attempt_id?, actor_id?)
```

## DDL

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE workspaces (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL
);

CREATE TABLE projects (
  id         TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL REFERENCES workspaces(id),
  name       TEXT NOT NULL,
  prefix     TEXT NOT NULL UNIQUE,           -- card key prefix, e.g. KBN
  card_seq   INTEGER NOT NULL DEFAULT 0,     -- per-project counter, bumped in-transaction
  settings   TEXT NOT NULL DEFAULT '{}',     -- see 09 for keys
  created_at TEXT NOT NULL
);

CREATE TABLE actors (
  id   TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('human','agent')),
  name TEXT NOT NULL UNIQUE
);

CREATE TABLE humans (
  actor_id     TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE,
  email        TEXT UNIQUE,
  auth_hash    TEXT,          -- reserved: login exists in schema, not in UI yet
  default_lang TEXT NOT NULL DEFAULT 'en'
);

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

CREATE TABLE project_members (
  project_id TEXT NOT NULL REFERENCES projects(id),
  actor_id   TEXT NOT NULL REFERENCES actors(id),
  role       TEXT NOT NULL DEFAULT 'member'
             CHECK (role IN ('owner','maintainer','member','viewer')),
  level      INTEGER,                        -- per-project override of agent.level
  domains    TEXT NOT NULL DEFAULT '[]',     -- restricted domains; [] = all
  PRIMARY KEY (project_id, actor_id)
);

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

CREATE TABLE card_links (
  from_card TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  to_card   TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  type      TEXT NOT NULL CHECK (type IN ('blocked_by','parent','relates','split_from')),
  PRIMARY KEY (from_card, to_card, type)
);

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

CREATE TABLE skills (
  id         TEXT PRIMARY KEY,
  project_id TEXT REFERENCES projects(id),   -- NULL = workspace-shared skill
  name       TEXT NOT NULL,
  version    INTEGER NOT NULL DEFAULT 1,
  content    TEXT NOT NULL,                  -- SKILL.md body
  sha        TEXT NOT NULL,                  -- content hash, workers sync by it
  UNIQUE (project_id, name)
);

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
CREATE INDEX idx_events_project ON events (project_id, id);  -- SSE cursor = events.id
CREATE INDEX idx_events_card    ON events (card_id, id);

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

CREATE INDEX idx_cards_queue   ON cards (project_id, stage, priority, min_level);
CREATE INDEX idx_cards_assignee ON cards (assignee_actor_id);
CREATE INDEX idx_attempts_card  ON attempts (card_id, started_at);
CREATE INDEX idx_links_to       ON card_links (to_card, type);
```

## Notes

- **Key generation.** `INSERT INTO cards` runs in one transaction:
  `UPDATE projects SET card_seq = card_seq + 1 ...; SELECT card_seq;` then
  `key = prefix || '-' || number`. Never reuse numbers.
- **External work queue.** `translation_jobs` rows are enqueued by the
  server when `canonical_hash` changes and `translation.mode != off`
  (refinement or explicit refresh); claim/lease/expiry uses the same
  machinery and TTL semantics as card attempts; a job is retried until
  `translation.max_attempts`. The consumer is a separate
  process — the server never translates (09-external-work). Future job types
  (CI, embeddings) add their own queue tables, same shape.
- **Lease = live attempt.** A card is leased iff an attempt row exists with
  `status='leased' AND lease_expires_at > now`. `assignee_actor_id` is a
  copy for cheap UI rendering; the attempt row is authoritative. A
  housekeeping job converts expired leases to `status='expired'`, clears
  assignee, and applies the `timeout` failure routing.
- **Reviews** are stored as events (`type='review.done'`,
  payload `{attempt_id, verdict, items:[{id, pass, note}]}`) plus comments
  for per-item
  notes. No separate reviews table in v1 — revisit if aggregation queries
  hurt.
- **Comments** are events too (`type='comment.added'`, payload `{text}`) —
  fewer tables, and the feed is already event-shaped. Revisit if threading
  is needed.
- **Attempt `status` vs `outcome`.** `status` is about the row's life:
  `leased` → `completed` (agent closed it), `failed` (closed with a failure
  debrief), `expired` (housekeeping: lease died), `abandoned` (a human
  released a live lease by hand — audited, and still counts as a failure).
  `outcome` is the debrief verdict: `success`, `failure`, or `partial` —
  part of the spec landed (normally followed by `split_card`, M2). `partial`
  counts against the attempt budget like a failure does: nothing un-counts it,
  and no review verdict reverses a charge (a reviewer accepting a partial and
  splitting the rest is how that work gets finished, not how the count is
  erased). `stage_from` is written at claim and read only by `get_attempts`.
- **Every event row is project-scoped.** `events.project_id` is not null for
  every registered type, including the `actor.*` and `skill.*` families: an
  actor may be shared across projects, but the *act* it took happened inside
  one of them. A cross-project feed is a union over scopes, never a schema
  change (10-M3).
- **Token scope vocabulary.** A scope string names something:
  `project:<project_id>` for board tools, `jobs:<kind>` for the job services
  of 06-jobs. Issuing a token for a project implies that project's scope; a
  listed scope that names nothing (`project:` alone) fails when the token is
  minted, never becomes a scope nothing can satisfy.
- Attempt-budget counts (`failed attempts per level`) are derived by query, not
  stored. An `attempts` row counts when **either** leg holds: its `status` is
  one of `failed | expired | abandoned` (`attempts.models.COUNTED_STATUSES`),
  **or** its `outcome` is one of `failure | partial` (`COUNTED_OUTCOMES`). The
  status leg exists for the rows that never got an outcome: a lease the
  housekeeping sweep closed carries `status='expired'` and `outcome` NULL, and
  `outcome != 'success'` is not true of NULL — that predicate silently
  un-counts the single most common runner-less failure, so it is the wrong
  query and the sets above are the right one. A failed review charges the
  budget without adding a row: `review.done` events carry `attempt_id`, the
  same query counts those events too, and each is attributed to the level of
  the actor who produced that attempt (02-reviews).
- **Level attribution is by the actor's current level**, read from
  `project_members.level` falling back to `agents.level`: an attempt stores no
  level snapshot, so an agent that was re-leveled carries its old failures
  along. Accepted at M1: re-leveling is rare, and an old failure carried to a
  new level only makes the escalation fire sooner there — which is the direction
  the ladder is meant to point. If history must stop moving, the honest fix is a `level` column on
  `attempts` — a schema change, which means this DDL plus a new revision, not
  a cleverer query.
- **The pragmas belong to the connection.** `PRAGMA foreign_keys = ON` above
  runs on the connection that built the schema and shapes nothing else: SQLite
  opens every *new* connection with foreign keys off. So the pragma is applied
  where connections are opened (`core.db`, both the write transaction and the
  read connection), or the FK clauses in this DDL are decoration the database
  never enforces. `journal_mode = WAL` is the exception — it is stored in the
  file, so it needs no per-connection repeat.
- **A link is a row, so it can be deleted.** `card_links` carries no status
  column: a `blocked_by` relationship exists or it does not, and removing one
  is a delete through the cards service (`unlink_card`, 06-tools) that writes a
  `card.unlinked` event. Same-project and no-cycle rules are in 02-rules;
  without the delete path the `env` failure class can strand a card for good.
- **The delimited entry grammar belongs to the terminal.** The four columns
  whose entries carry named fields — `acceptance` `[{id,text,verify}]`,
  `verification` `[{cmd,note}]`, `context_pointers` `[{path,note}]` and
  `attempts.verification_results` `[{cmd,ok,output_ref}]` — are JSON text, and
  the MCP door carries them as JSON. The terminal types one entry per flag, each
  entry a delimited value in the field order the DDL comments above name
  (`labels` is the odd one out: one string per flag, never cut). How such an
  entry is cut was never written anywhere in these docs — 09-server-internals
  says so outright — and it is written here now, because the parser is about to
  enforce it: **a separator is a field boundary unless it is escaped, and the
  last field keeps everything after the last boundary.** The first
  `len(fields) - 1` unescaped separators are the boundaries and whatever follows
  the last of them belongs to the last field, which is why a verify command
  holding a quoted alternation — `a1|a text|grep -nE "left|right" notes.md` — is
  a well-formed entry today and stays one. The escape spellings are `\|` for a
  literal separator and `\\` for a literal backslash, and they are resolved in
  the fields **before the last one**; the last field is stored exactly as typed,
  because in the remainder no separator can become a boundary and there is
  nothing there to escape — a regex `\|` sitting in a `verify`, a `note` or an
  `output_ref` keeps the bytes it was typed with. Any other backslash is
  verbatim: the store is full of `\.` patterns and paths, and a rule that ate
  them would be a worse bug than the cut it fixes. An entry that escapes a
  separator in a field before the last one has declared it knows this grammar,
  and for that entry the declared order is exact: at most `len(fields) - 1`
  unescaped separators, and a surplus is refused rather than pushed into the
  last field — `MALFORMED_ARGUMENT`, whose `details` name the entry, the
  expected order and the offset of the first surplus separator (06-conventions).
  An entry that declares no escape is cut exactly as it has always been, so
  nothing this board stores correctly today changes shape. What is left is an
  asymmetry, and it is a fact about stored data rather than a defect to smooth
  over: entries written before this rule keep their bytes, a field ending in a
  lone backslash included, and no verb of this build repairs one.
- **A required value is a non-empty string.** The four list columns carry
  objects with named fields, and the keys a read needs to name an item —
  `id` and `text` for `acceptance`, `cmd` for `verification`, `path` for
  `context_pointers` — are required: an item whose value for one of them is
  the empty string is refused `MALFORMED_ARGUMENT` at the write, naming the
  column, the item's position and the key, so the caller knows which flag to
  retype. Optional values (`verify`, `note`) stay allowed to be absent or
  empty. `labels` carries bare strings and has no required keys, so the rule
  does not reach it.
