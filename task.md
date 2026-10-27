# kabanai — implementation brief

You are implementing **kabanai**: a kanban board where AI agents are the
primary workers and humans are the escalation layer. Read the docs first —
they are the source of truth and were written deliberately. This file is the
handoff: what to build, in what order, and which rules are non-negotiable.

## 0. How to work

1. Read, in this order: `README.md`, `docs/01-overview.md`,
   `docs/02-lifecycle.md`, `docs/03-data-model.md`, `docs/04-card-spec.md`,
   `docs/05-agents.md`, `docs/06-mcp-api.md`, `docs/07-git-integration.md`,
   `docs/08-web-ui.md`, `docs/09-architecture.md`, `docs/10-roadmap.md`.
   `docs/ru/*` are translations — English originals are the authority.
2. **Docs win over your preferences.** If you disagree with a design decision,
   do not silently deviate: change the doc, then the code, in one commit, and
   say so. Never leave code and docs contradicting each other.
3. Build **M0, then M1, then stop** and report (see §5). M2+ are described in
   `10-roadmap.md` but are out of scope for this pass unless told otherwise.
4. Everything you add must be covered by a test. No "will test later".
5. Russian strings never appear in code, DB, API, or logs — the board speaks
   English internally; RU labels exist only in the web UI translation layer.

## 1. Hard constraints (violating these = rework)

- **The server computes nothing heavy.** No git subprocesses, no clones, no
  model calls, no translation, no embeddings inside the server process. Git
  state arrives *only* as reports (`link_branch`, `report_branch_state`) and
  is stored in the `card_branches` ledger. No git-host credentials on the
  server, ever.
- **No magic numbers.** Every operational constant (payload token caps, debrief
  caps, lease TTLs, attempt budget, branch prefix, idle backoff, heartbeat
  interval, housekeeping tick) is a named key in the settings model, deep-merged
  `projects.settings` → system config → defaults. A literal number in a
  service module is a defect.
- **Writes go through a module's service layer only.** No module writes another
  module's tables. Cross-module reads by FK/join are allowed while there is one
  database; direct foreign writes are not. This is what makes the later
  microservice split mechanical.
- **Every mutation emits a typed event** in the same transaction (`events` row
  doubles as the SSE outbox). Events are the audit trail: reviews, comments and
  flags are event rows, not separate tables.
- **MCP and REST are thin transports** over the same service layer. No business
  rules inside tool handlers.
- **No MCP tool performs git.** Not even read-only ones in MVP.
- **Tokens:** sha256-hashed at rest, project-scoped, expiry, one per agent.
  Agent identity → `actors` row; every mutation carries `actor_id`.
- **Budget violations are errors, never silent truncation:** `BUDGET` with the
  measured count and the cap.
- Levels are enforced **server-side**, never trusted from the client.
- Devops execution, translation service, runner wrapper, auth UI, approval
  inbox: **schema/contracts reserved, not implemented** in this pass.

## 2. Stack and tooling (fixed)

- Python 3.13, FastAPI, SQLAlchemy 2.0 **async** + `aiosqlite`, Alembic,
  Pydantic v2 + `pydantic-settings`, official `mcp` SDK (FastMCP, streamable
  HTTP) mounted in the same app, `sse-starlette` for SSE. `uv` for env/deps,
  `ruff` + `pyright`, `pytest` (+ `pytest-asyncio`, `httpx` for ASGI tests).
- Frontend: TypeScript + React (Vite), TanStack Query, `EventSource`. Built to
  static and mounted by the backend at `/`. Not in M0/M1.
- DB: SQLite in WAL mode, ULID primary keys as TEXT, JSON stored as TEXT with
  Pydantic validation at the edge.
- Layout, module names, split rules: `docs/09-architecture.md`.

```
backend/kabanai/{main.py, modules/, mcp/, events/, core/, migrations/}
worker/kabanai_worker/     # M2 — create the package dir only if free
frontend/                  # M3
```

## 3. The parts that must not be improvised

These are the load-bearing rules. Reimplementing them "more simply" breaks the
design.

**Stages (7, fixed, CHECK-constrained):**
`backlog → refinement → ready → in_progress → review_queue → in_review → done`.
`blocked`, `needs_human`, `risk` are **flags**, never stages. There is no
`blocked` column: blocked-ness is *derived* from open `card_links.blocked_by`
rows — one source of truth, so nothing can drift out of sync with it.
`needs_human` / `risk` / `suggest_split` live in `cards.flags` (JSON) as in
`docs/03-data-model.md`.

**Lease = live attempt.** Claim is atomic (`claim_task` / `next_task`); the
loser gets `ALREADY_CLAIMED`. Heartbeat = any authenticated MCP call. TTL from
settings (`lease.agent_ttl_min` 45, `lease.human_ttl_days` 7, no renewal cap);
an attempt older than `lease.stale_factor` (3) × TTL gets an event and
`needs_human` if still leased. A **server-side** housekeeping task (tick
`housekeeping.tick_s` = 30 s — server-scoped, not `worker.*`, because it
must work in the runner-less MVP; asyncio, no cron) releases expired
leases, returns the card to `ready`
and writes an auto debrief with `failure_class=timeout`, `{auto: true}`.

**Attempt budgets.** `escalation.attempt_budget_per_level` (2) failures per
(card, level) → raise `min_level`; above the max agent level → `needs_human`.
Counted as attempts with `outcome != 'success'` (a `partial` counts unless a
reviewer accepts it) **plus** `review.done` events with `verdict:'fail'` —
failed reviews create no attempt row but carry `attempt_id` and must be
counted by the same query. Reset when `min_level` changes: humans lowering
`min_level` reset the budget, agents may only raise it.

**Failure routing by `failure_class`** (`spec_unclear | too_hard | test_fail |
env | access | timeout | other`) — exact table in `docs/02-lifecycle.md`.
`spec_unclear` → `refinement`; `access` → `ready` + `needs_human`; `env` →
`ready` plus an auto-created infra fix card and a `blocked_by` link to it.
No special cases, no agent-side overrides.

**Card-as-spec.** Canonical English fields + `i18n` JSON column. Agents only
ever read canonical fields; localized text is never in a payload. Card payload
is flat text, built by the server, capped by settings
(`limits.card_payload_tokens` 1200, `limits.debrief_summary_tokens` 500,
`limits.debriefs_in_payload` 3, `limits.description_words` 400,
`limits.title_chars` 80). `get_card_raw` returns stored JSON, `get_card`
returns the rendered payload + the caps the agent must respect.

**Debrief.** Exactly one per attempt, schema in `docs/04-card-spec.md`. In the
runner-less MVP the agent writes it itself; the only backstop is lease expiry.
Do not invent extra automatic closures — that is the wrapper's job in M2.

**Attempt row semantics** (`docs/03-data-model.md`): `status`
(`leased|completed|failed|expired|abandoned`) is the row's life — `expired`
is set by housekeeping, `abandoned` when a human releases a live lease by
hand; `outcome` (`success|partial|failure`) is the debrief verdict.
`suggestion` and `verification_results` are attempt columns, not debrief-only
blobs. `stage_from` is written at claim and read only by `get_attempts`. A
failed review creates **no** attempt row but **does** count against the
attempt budget — the `review.done` event carries `attempt_id` and the budget
query counts it alongside failed attempts.

**Branch ledger.** `card_branches(card_id, branch, base, state, head_sha, …)`,
state `open → pushed → merged | abandoned`, always from reports. `cards.branch`
is the convenience mirror. Merging is *authorized* by the board
(`request_merge`: review passed, actor eligible, stacked-graph dependency order
checked) and *executed elsewhere* — in this pass, by the agent itself.

**Repo layout facts** (`worktrees/`, `runs/`, per-attempt worktree, commit
convention `kaban(KBN-42): …` + `Kaban-Attempt:` trailer) live in the docs for
M2. Only the commit-convention text belongs in MVP docs/seed material; the
server never runs git.

## 4. Scope of this pass

### M0 — skeleton (schema + CLI)
- FastAPI app + `kabanai` console entry point; Alembic with the **full**
  `docs/03-data-model.md` DDL in the first revision — including all
  multi-user/multi-project columns (`workspaces`, `projects`, `actors`,
  `humans`, `agents`, `project_members`, `api_tokens`) and the
  `translation_jobs` queue table. Nothing is "added later".
- Settings model (`core.config.ProjectSettings`) covering every key in
  `docs/09-architecture.md` + `worker.*`, with the deep-merge chain and the
  token-counting helper in `core.limits` (exact tokenizer when available,
  documented `chars/4` fallback).
- CLI: `project add`, `human add`, `agent add`, `token issue`, `card add`,
  `card move`, `card list`, `branch report <key> <branch> <state> [sha]`
  (human-side writer of the branch ledger — without it the `done` gate is
  unsatisfiable before MCP exists), `backup`.
- Events + module boundaries enforced from the first commit.
- **Done when:** a human moves one card through all 7 stages using only the
  CLI, events recorded, and a second project + second human appear with zero
  schema changes.

### M1 — agent loop (MVP core, runner-less)
- MCP endpoint (streamable HTTP) with the tools of `docs/06-mcp-api.md` needed
  for the loop: `whoami`, `next_task`, `claim_task`, `heartbeat`, `get_card`,
  `get_card_raw`, `list_cards`, `get_attempts`, `update_card`, `move_stage`,
  `complete_attempt`, `post_debrief`, `add_comment`, `flag_card`,
  `link_branch`, `report_branch_state`. Level checks, the error codes exactly
  as listed in `docs/06-mcp-api.md` (`NO_TASK, ALREADY_CLAIMED, ILLEGAL_MOVE,
  LEVEL_REQUIRED, NOT_LEASE_HOLDER, STALE_LEASE, UNKNOWN_CARD, BUDGET`),
  idempotency on `claim_task`/`complete_attempt`. `get_card` honors
  `include_debriefs`: default `limits.debriefs_in_payload`, `0` suppresses the
  section, values above the cap clamp to it — never a silent truncation of the
  payload itself.
  Tools that belong to later milestones (`split_card`, `create_subtask`,
  `record_review`, `request_merge`) return `NOT_IMPLEMENTED` with the milestone
  named — registered or absent, but pick one and be consistent; document it.
- Token auth (project-scoped, sha256), lease mechanics, housekeeping ticker,
  auto-timeout debrief.
- Job-queue REST contract (`docs/06-mcp-api.md`, "Job-services REST contract")
  may ship as endpoints + table with `translation.mode=off` — no consumer.
- Server contains **no git code at all** — grep your tree to prove it.
- **Done when (each proven by a test or a scripted demo):**
  1. one manually launched session (a human running `claude -p` or interactive
     Claude Code with `.mcp.json`) claims a `ready` card, does the work,
     self-reports branch state, and closes the attempt end to end;
  2. an under-specified card gets a `spec_unclear` debrief that routes it back
     to `refinement`;
  3. a killed session's lease expires → card returns to `ready` with an auto
     `timeout` debrief;
  4. two simultaneous claimants of one card → exactly one winner, the other
     gets `ALREADY_CLAIMED`;
  5. a payload over `limits.card_payload_tokens` is refused with `BUDGET` and
     never truncated.

Then **stop** and report what was built, what was deferred, and any doc change
you made.

## 5. Verification commands (must pass before you report)

```
uv run ruff check .
uv run pyright
uv run pytest -q
uv run alembic upgrade head           # from empty file
uv run alembic downgrade base && uv run alembic upgrade head
```

Plus these manual checks:
- `grep -rn "subprocess\|git \|GitPython\|dulwich" backend/kabanai` → nothing
  that touches git.
- Second DB insert path attempt (write another module's table from a foreign
  module) is not possible without going through a service.
- Fresh clone → `uv sync` → `alembic upgrade head` → CLI demo works.

## 6. Known open questions (do not decide alone)

1. Subtask sizing guidance in prompts ("one-session-sized" per model) — needs
   calibration runs; leave the guidance text in a settings key, not a literal.
2. Whether `verification` commands run in a container by default — decided
   before devops execution opens (M5). Not your problem now, but never couple
   the verification *record* to a specific executor.
3. Multiple agents on one card (plan/execute pair) — would be a second lease
   *kind*, not a schema change. Keep `attempts`/lease code free to express it.

## 7. House rules

- One card of work = one branch named per `git.branch_prefix` + card key, even
  for your own development. Commit convention `kaban(KBN-<key>): …`.
- Keep `docs/` updated in the same commit as the code that changes behavior.
- If you translate anything for the UI, update `docs/ru/` counterparts of any
  doc you edit (Russian docs mirror English one-to-one, same numbering).
- No `TODO` without a card key or an issue reference.
