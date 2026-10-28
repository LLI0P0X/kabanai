# 09. Architecture

## Stack

- **Backend: Python 3.13 + FastAPI.** SQLAlchemy 2.0 (async) + `aiosqlite`,
  Alembic for migrations, Pydantic v2 + `pydantic-settings` for config.
  MCP served by the official `mcp` Python SDK 2.x (`MCPServer` — 2.x renamed
  `FastMCP`, see docs/mcp-sdk-2.3.0-recipe.md), streamable HTTP, wired into
  the same app; SSE via `sse-starlette`. `uv` for deps/env,
  `ruff` + `pyright`, `pytest`.
- **Worker runner: same repo, separate process** (`python -m kabanai.worker`
  / console script `kabanai-worker`) — **built at M2, the MVP is
  runner-less**. It talks to the server over MCP/HTTP
  only — the process boundary that a microservice split starts from already
  exists on day one.
- **Frontend: TypeScript + React (Vite), TanStack Query, SSE via
  EventSource.** Built to static assets and mounted by the backend at `/`;
  in dev, Vite proxies API/MCP/SSE to the backend. Single deploy artifact:
  one container image (backend + built frontend); workers run on any host
  with python + git + claude CLI.
- **DB: SQLite (WAL)** as before. Async SQLAlchemy keeps SQL portable;
  Postgres is a migration when a service split demands it, not a rewrite.

## Modular monolith — the microservice path

Not microservices now; a layout that makes splitting later mechanical:

```
backend/kabanai/
  main.py                  # composition root: app, routers, static mount
  modules/
    projects/  actors/  cards/  attempts/  reviews/  skills/  gitops/
      each module: router.py (REST) · service.py (rules) · repo.py (SQL)
                   · models.py · events.py (event types it emits: `MODULE`
                     names the module, `EMITS` is its half of the bus's
                     `EVENT_OWNERS` — a type no module claims is a defect)
  mcp/                     # MCPServer tool defs → call module services
  events/                  # bus: in-process pub/sub now, adapter interface
  core/                    # db, config, ulid, token hashing (+ the
                           #   *presentation* of a bearer: actor, scopes,
                           #   level, role), errors, limits
worker/kabanai_worker/     # runner wrapper (05 contract), MCP client
frontend/                  # React + TS
```

Split rules (obey from M0 so they are cheap forever):

1. **Writes only through a module's service layer.** Cross-module FK reads
   and join-queries are allowed while one DB; direct writes into another
   module's tables are not. That makes each module's tables its future
   service's private schema.
2. **Side effects flow through the event bus.** Modules publish typed
   events (`card.moved`, `attempt.debriefed`, …); SSE, audit rows and any
   future consumer are subscribers. Swapping the in-process bus for Redis
   Streams / NATS is one adapter. The bus checks ownership before it writes:
   a type registered to another module — or carrying a payload that is not
   the registered shape — raises rather than gets filed quietly. A refreshed
   lease is an act too: `lease.touched` belongs to `attempts` (a lease is a
   live attempt row, 05-leases), so every lease-refreshing call shows up in
   the feed.
3. MCP and REST are thin transports over the same services — they are
   already network boundaries, so an extracted service keeps the same
   public interface for its consumers.
4. Likely first extractions when scale demands: `cards+attempts` (hot
   path), then `gitops` (small, but it owns merge-order authority).
   `worker` and the translation service are already separate processes
   from day one. `projects/actors` become shared reference data —
   duplicate rather than serve, at that size.

## Config philosophy — no magic numbers

Every operational constant is a **named setting**, resolved by deep-merge:
`projects.settings` (DB, per project, editable in UI) → system config
(env / `kabanai.toml`) → built-in defaults. Defined in one Pydantic model
(`core.config.ProjectSettings`) so the full surface is discoverable and the
UI can render settings from the schema.

One env namespace feeds both roles, so the chain is one layer deep **per role**,
and the cut runs both ways: `KABANAI_LIMITS__CARD_PAYLOAD_TOKENS` names a
project-scoped key and must not be rejected as an extra input when the system
settings are read, while `KABANAI_HOUSEKEEPING__TICK_S` names a server-scoped
one and must not be rejected when a project's settings are read — the lease
sweep's own tests set it, and a project read that failed on it would strand
every card. `core.config.SYSTEM_GROUPS`, derived from the model rather than a
list of names copied into a service, is the split both reads make: the system
read keeps only those groups, the project read keeps only the groups
`ProjectSettings` declares. A group neither role declares still fails loudly,
against the closed model.

| Key | Default | Meaning |
|---|---|---|
| `limits.card_payload_tokens` | 1200 | hard cap for `get_card` payload |
| `limits.debrief_summary_tokens` | 500 | debrief `summary` cap |
| `limits.debriefs_in_payload` | 3 | how many past attempts inline |
| `limits.description_words` | 400 | card description cap |
| `limits.title_chars` | 80 | title cap |
| `lease.agent_ttl_min` | 45 | agent lease TTL |
| `lease.human_ttl_days` | 7 | human lease TTL |
| `lease.stale_factor` | 3 | attempt older than N×TTL → flag |
| `escalation.attempt_budget_per_level` | 2 | failures before re-level |
| `escalation.infra_fix_min_level` | 2 | `min_level` of the `infra-fix` card the `env` class reuses or creates (02-routing) |
| `levels.max_agent_level` | 3 | highest level an agent can hold; a card needing more leaves every agent queue (02-escalation) |
| `git.branch_prefix` | `kaban` | branch namespace |
| `git.default_branch` | `main` | merge target / base |
| `models.refinement / in_progress / in_review` | null | per-stage model override for spawned sessions |
| `translation.mode` | `off` | `off \| api \| local` |
| `translation.model / endpoint` | — | provider settings |
| `translation.max_attempts` | 3 | job tries before a `translation_jobs` row fails |
| `execution.targets` | `[]` | host labels where devops work belongs — routing hint + documentation only, no dispatch (07-devops) |
| `risk_default` | `low` | card risk unless labeled |
| `domain.default` | `code` | card domain unless set |
| `stage.backlog / refinement / ready / in_progress / review_queue / in_review / done` | 1 / 2 / 1 / 1 / 1 / 2 / 2 | default minimum level to **enter** each stage — the last column of the 02-stages table, so the state machine reads its thresholds here instead of carrying them; a move under them answers `LEVEL_REQUIRED` |
| `guidance.infra_fix_title` | `Infra fix: environment is blocking work` | title the server gives the `infra-fix` card the `env` class creates (02-routing) |
| `guidance.timeout_debrief` | `Lease expired with no heartbeat; no debrief was filed.` | the `summary` of the auto `timeout` debrief — written onto the attempt row, not only into the event (04-debrief) |
| `guidance.subtask_sizing` | empty | sizing text for refinement prompts; empty until 10-open-question-1 is calibrated. It is a setting precisely so that no service holds a literal prompt string |

Server-scoped constants, same mechanism: `housekeeping.tick_s` (30) — the
lease-housekeeping tick, which must exist in the runner-less MVP, and whose
non-positive value is the documented test hook (the house sweeps once and stops,
so a lease-expiry test can watch one sweep without waiting for a tick);
`serving.mcp_path` (`/mcp`) and `serving.origin` (`http://board.local`) — where
the MCP door answers and the audience a bearer is presented to, read once when a
door is built, because a mount path and an audience are structural, not per-call
values (06-mcp-api names the route);
`core.limits.FALLBACK_CHARS_PER_TOKEN` (4) — the divisor of the model-free
count used when a project configures no tokenizer: `ceil(chars / 4)`, a width
guard. It rounds the **division** up, not the token count, so it is not an
upper bound on a real tokenizer — text denser than 4 characters per token
measures low (04-card-spec states both halves); `REFUSAL_STATUS` (403) — a plain
module constant, and which module matters here: the composition root
(`main.py`), not `core.limits`, because which HTTP status carries a refusal is a
fact about how a transport is assembled, not about what a service will allow. The
refusal body is the contract; the status is only its envelope (06-mcp-api).

Worker-side constants (they only matter once the wrapper exists, M2):
`worker.idle_backoff_s` (300), `worker.heartbeat_min` (10),
`worker.max_concurrent_attempts` (1 — the default that a runner's own
`max_concurrent_attempts` overrides, 05-config; the effective per-agent
value is snapshotted into `agents.config` and is what the pickup filter
reads).

Enforcement points:
- **Server-side rejection, never silent truncation** — on either side of the
  same width. Over-cap text → `BUDGET` error (06) with the measured count and
  the cap; and a card whose *rendered* payload is over `limits.card_payload_tokens`
  is refused by `cards.service.payload` on **read** as well. Two different jobs,
  and they are worth keeping apart: the **write**-side cap is what guarantees no
  edit ever lands a payload this door could not render, so no card becomes
  unrenderable by being edited; the **read**-side gate exists for payloads that
  predate a lowered cap or came from another writer, and it surfaces them as a
  named refusal rather than quietly handing the agent a shortened card. Either
  way the model must compress and resend.
- Token counting: exact tokenizer of the executing model when available
  (`KABANAI_TOKENIZER` → `core.limits.TOKENIZER_MODULE_ENV`), else
  `ceil(chars / FALLBACK_CHARS_PER_TOKEN)` — documented helpers in `core.limits`,
  where the fallback is a model-free width guard rather than the model's own
  count. Budgets are operational guardrails, not billing.
- The wrapper (once it exists) reads the merged settings for the card's
  project before spawning a session (model overrides, budgets go into the
  initial prompt too, so the agent knows its caps without rediscovering
  them); in the MVP the same values ride in the card payload from
  `get_card`.

## Server internals

- `modules/*/repo.py` owns SQL (SQLAlchemy Core for explicit queries; no
  ORM magic in services). Migrations in `backend/kabanai/migrations/`
  (Alembic), all multi-user columns in the first revision (M0).
- Every mutation = one transaction: row(s) + `events` insert +
  `updated_at` bump; the event row doubles as the SSE outbox.
- Lease housekeeping: asyncio task (tick `housekeeping.tick_s`, 30 s)
  expires dead leases and applies timeout routing. No external cron in the
  server.
- **One MCP door per server instance.** The door (server object + tool registry +
  its one ASGI app) is built when the app is built, never shared module-level: the
  SDK's session-manager `run()` is one-shot per instance (*verified*), so a second
  server over the same door dies. The parent app mounts the door at `/` (the door
  answers the whole configured `serving.mcp_path`) and the parent's lifespan must
  enter the door's `run()` — Starlette does not run a mounted sub-app's lifespan
  (*verified*).
- The door's bearer is `authenticate` itself: `mcp/verifier.py` translates only the
  shape ("usable / not usable" → `401 invalid_token`), it does not re-implement a
  check (06-mcp-api: one service layer, `SCOPE_DENIED` stays a body, not a 401).
- **SQLite pragmas are per connection.** `PRAGMA foreign_keys` is off by
  default for every new connection, so the pragma written at the top of the
  03 DDL shapes only the migration's own connection: it has to be issued where
  the server opens connections (`core.db`, write and read alike), or every FK
  in the schema is decoration. `journal_mode = WAL` is durable in the file and
  needs no repeat.
- **One live lease per card is a transaction rule, not a unique index.** The
  claim is a read ("does a live lease exist?") followed by a write, and SQLite
  takes its write lock lazily, so two deferred transactions can both read "no
  lease" before either writes. The claim therefore opens its write transaction
  **immediately** (`BEGIN IMMEDIATE`) and re-checks the live-lease guard inside
  that same transaction, with the lock already held. A unique index cannot
  stand in for it: "at most one *live* lease" is not expressible, because an
  expired-but-not-yet-swept row still carries `status='leased'` until
  housekeeping flips it — so the guard is load-bearing, the sweep is what makes
  a dead lease stop counting, and the acceptance proof is a test with two real
  racing claimants (10-M1), not an index that looks reassuring.
- **No clones, no git subprocesses, no git-host credentials on the
  server.** The `gitops` module is a ledger: `card_branches` state ingested
  from reports — the agent's own in the MVP, the wrapper's later
  (07-layout) — plus merge-order validation.

## Worker runner — lives where the agent lives

**Does not exist in the MVP** (05-mvp) — humans start sessions by hand.
When it lands (M2): a daemon on the dev's laptop, build box or ops server,
implementing the 05 contract: config → skills sync → `next_task` → local
clone fetch + worktree → **session-driver spawn** (reference driver:
`claude -p` headless; analog-CLI shims deferred until adopted,
05-session-driver) →
push + `report_branch_state` → guaranteed attempt closure → transcript to
`runs/` **on the agent host** (local disk; object storage is a later
candidate, 10). Deployment: systemd unit (servers) or user-level launcher
(laptops); idle backoff `worker.idle_backoff_s`. The worker never opens
the board DB — MCP + HTTPS only — so agent hosts can be anywhere,
including behind NAT.

## External work services — no heavy work in the server process

Hard rule: the server does no git, no model calls, no translations.
Anything heavier than a DB transaction is an **external job-claiming
service**, shaped exactly like the agent runners:

- **Translation service**: not built at MVP start (`translation.mode=off`);
  queue table + REST contract reserved since M0. When built: stateless,
  N replicas, loop = `claim → translate (ollama/API per project settings)
  → post result`. Idempotent per `(card_id, lang, src_hash)`; dead workers
  handled by job-lease expiry — same machinery as card leases (03-jobs,
  06-jobs). Own container / systemd unit whenever it appears.
- Same template for future consumers: native CI runner, embeddings/search,
  webhook fan-out.
- Server role stays thin: enqueue jobs (canonical hash changed, or explicit
  refresh), expose claim endpoints, validate and store results.

## Security stance

- Agent tokens: sha256-hashed at rest, project-scoped, expiring, one per
  agent, rotatable from the UI.
- Git-host ACL mirrors the board's permission matrix: agent git accounts
  push only `kaban/*` (receive-hook, delivered at M4); `main` accepts
  pushes only from
  merge-capable accounts, and those merge only under a `request_merge`
  grant — executed by the wrapper, or by the agent itself in the
  runner-less MVP (07-merge). The board server itself holds
  no git-host credentials — only the agent hosts do (in the MVP, the
  developer's own git credentials).
- Devops execution is post-MVP. When it opens: dedicated unprivileged
  user + **targeted `sudo` via the agent CLI's permission allowlist**
  (specific commands in settings.json, never blanket root);
  `verification` commands as the safety net; `risk=high` → human gate.
  A dangerous-command approval bridge (agent prompts surfaced in the web
  UI for human approve/deny) is the alternative/companion to static
  allowlists — candidate, not MVP (10). Full sandboxing out of v1 scope.

## Backups

`kabanai backup` → SQLite `VACUUM INTO` snapshot. Repos have their own
remotes; `runs/` transcripts are disposable by policy (documented as such).
