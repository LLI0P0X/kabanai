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
- **Frontend: TypeScript + React (Vite), TanStack Query, SSE via a
  fetch-based stream reader** — the per-project stream requires the
  `Authorization` header (08 Live updates) and native `EventSource` cannot
  set headers, while the alternative, a token in the query string, is
  refused thinking: a token in a URL lands in access logs and proxies. The
  page reads the stream with `fetch` and parses the SSE frames itself
  (KBN-82 amendment; the Stack line used to say "SSE via EventSource").
  Built to static assets and mounted by the backend at `/`;
  in dev, Vite proxies API/MCP/SSE to the backend. Single deploy artifact:
  one container image (backend + built frontend); workers run on any host
  with python + git + claude CLI.
- **DB: SQLite (WAL) is what the board runs on today; PostgreSQL is the
  deployment store.** Async SQLAlchemy keeps SQL portable, so the port is a
  migration and not a rewrite; the port itself is a 10-candidates item, which
  is why nothing in the code may lean on a SQLite default while the board is
  still on one (09-server-internals).

## Modular monolith — the microservice path

Not microservices now; a layout that makes splitting later mechanical:

```
backend/kabanai/
  main.py                  # composition root: app, routers, static mount
  modules/
    projects/  actors/  cards/  attempts/  reviews/  skills/  gitops/  jobs/
      each module: router.py (REST) · service.py (rules) · repo.py (SQL)
                   · models.py · events.py (event types it emits: `MODULE`
                     names the module, `EMITS` is its half of the bus's
                     `EVENT_OWNERS` — a type no module claims is a defect)
  mcp/                     # MCPServer tool defs → call module services
  events/                  # bus: in-process pub/sub now, adapter interface
  core/                    # db, config, ulid, token hashing (+ the
                           #   *presentation* of a bearer: actor, scopes,
                           #   level, role), errors, limits
  tools/                   # repository-side readers: no tables, no repo, no
                           #   service layer, never reachable from the server
                           #   process, never a board verb (the mirror rules
                           #   live under "External work services", below)
worker/kabanai_worker/     # runner wrapper (05 contract), MCP client
services/kabanai_translation/  # the translation service (09-external-work):
                               #   claim -> translate -> post loop, jobs REST
                               #   client + providers; its own deployment
frontend/                  # React + TS
```

The file list is the shape of a module that owns a table. A module whose state
is events only carries `service.py` and `events.py`: `repo.py` and `models.py`
arrive with its first table, and `router.py` with its first route. `reviews` is
that shape — docs/03 stores a review as its `review.done` event row and keeps
no table for them in v1 — so it owns the event, the rules that route it, and no
SQL of its own.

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
| `limits.card_payload_tokens` | 1200 | one cap, five subjects, named as the `BUDGET` refusal names them: `card.payload` — the *rendered* card text, measured at create, at update, and at the **first** branch write for a card (the `BRANCH:` line `link_branch` puts in that render, 06) as the card would read afterwards — so no edit and no link ever lands a card too wide to read back — and again on read; `card.comment` — one comment, which is why a long review verdict is split into two comments and never cut; `attempt.verification_results` — the whole verification blob an attempt reports; and since 2026-11-02 (KBN-63) two more subjects of this same cap rather than new keys — `attempt.pointers`, the pointer object an attempt reports, and `attempt.usage`, what that run measured. `attempt.pointers` names **one column, not one verb**: it opened against the close, and the same day (KBN-65) the same subject was extended to the `post_debrief` report that writes that very column — a **spec change made on purpose**, since one name for one column is what stops the two writes being measured two different ways, and 06's `post_debrief` row carries the kind guard and the cap that landed with it. The subjects are measured on the JSON text their column would hold, the same form the sibling `attempt.verification_results` is measured on, and each is refused at **both** doors with `BUDGET` naming the subject, the unit, the cap and the measured count, storing nothing of the refused report (06-tools) — for a debrief that means nothing of its routing either (06-conventions, KBN-59). A report wide enough to refuse is a report nobody asked for: the attempt stays live, so the actor files a narrower one under the same `attempt_id` instead of costing the card a second attempt. No subject is ever truncated, and no new setting key joined this — the cap is one cap precisely so a wide report is measured once, whichever column carries it; Enforcement points below splits the payload cap into its write and read sides |
| `limits.debrief_summary_tokens` | 500 | debrief `summary` cap |
| `limits.debriefs_in_payload` | 3 | how many past attempts inline |
| `limits.description_words` | 400 | card description cap |
| `limits.title_chars` | 80 | title cap |
| `limits.reason_chars` | 2000 | cap on the `reason` prose a caller states (`move_stage`, `unlink_card`) — deliberately generous: the cap stops a runaway dump reaching the feed, it does not shorten a real explanation (06-conventions) |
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
| `guidance.subtask_sizing` | empty | sizing text for refinement prompts; empty until the first item of 10-open is calibrated. It is a setting precisely so that no service holds a literal prompt string |

Server-scoped constants, same mechanism: `housekeeping.tick_s` (30) — the
lease-housekeeping tick, which must exist in the runner-less MVP, and whose
non-positive value is the documented test hook (the house sweeps once and stops,
so a lease-expiry test can watch one sweep without waiting for a tick);
`serving.mcp_path` (`/mcp`) and `serving.origin` (`http://board.local`) — where
the MCP door answers and the audience a bearer is presented to, read once when a
door is built, because a mount path and an audience are structural, not per-call
values (06-mcp-api names the route). `mcp_path` is used **exactly as given**: no
shape rule is applied to it, and a bad value is not a startup refusal. That is a
decision, not an oversight — a wrong value moves the door to a URL nobody asked
for, which is an operator's own misconfiguration to notice, and the service still
serves everything else; nothing about the board's behavior silently changes
behind it, so a validation rule would buy a louder typo for the price of refusing
to start. The `.mcp.json` a client carries names the same URL, so both sides of
the mistake are in one operator's hands (06-mcp-api);
`serving.static_dir` (`frontend/dist`) — the directory the composition root
serves the built frontend from at `/` (Stack above), read once when the app is
built for the same structural reason; relative to the process's working
directory, like `kabanai.toml` itself, and a directory that does not exist owns
nothing and serves nothing — the parent's own answers stand — which is the state
of a checkout before the first `npm --prefix frontend run build`;
`database.busy_timeout_ms` (5000) — how long the driver waits for the store's
write lock before the service stops waiting. It is a setting because the wait is
an operational choice, not a driver default nobody named: one writer at a time is
normal in this design (the CLI and a server process touch the same file, and two
claimants racing for one card is a tested scenario, 05-leases), so the number has
to be big enough that a real handoff *waits* instead of erroring, and small
enough that a wedged writer surfaces as a refusal inside one tool call rather
than a hung session. Expired, it answers `BUSY` (06-conventions) carrying the
timeout that ran out;
`auth.hash_algorithm` (`sha256`), `auth.hash_iterations` (600000) and
`auth.salt_bytes` (16) — how a human password is hashed before it lands in
`humans.auth_hash` (08-auth, KBN-96): the stdlib KDF is PBKDF2
(`hashlib.pbkdf2_hmac`), `hash_algorithm` the digest name it runs with,
`hash_iterations` its work factor, `salt_bytes` the width of the per-password
salt. A stored hash is self-describing (algorithm, iterations, salt), so
moving a key re-hashes only new writes and never locks an existing one out;
`auth.session_secret` (—) — the key the session cookie is signed with
(08-auth): unset, the server generates one at startup and holds it in process
memory, so a restart ends every session and a multi-process deployment names
the key. The humans table is global (03-ddl: no project column), so the group
is server-scoped like the keys above, not a project key;
`core.limits.FALLBACK_CHARS_PER_TOKEN` (4) — the divisor of the model-free
count used when a project configures no tokenizer: `ceil(chars / 4)`, a width
guard. It rounds the **division** up, not the token count, so it is not an
upper bound on a real tokenizer — text denser than 4 characters per token
measures low (04-card-spec states both halves); `REFUSAL_STATUS` (403) — a plain
module constant, and which module matters here: the composition root
(`main.py`), not `core.limits`, because which HTTP status carries a refusal is a
fact about how a transport is assembled, not about what a service will allow. The
refusal body is the contract; the status is only its envelope (06-mcp-api).

Worker-side constants. `worker.idle_backoff_s` (300) and
`worker.heartbeat_min` (10) belong to the wrapper and only matter once it
exists (M2). `worker.max_concurrent_attempts` (1 — the default that a
runner's own `max_concurrent_attempts` overrides, 05-config) is read
**now**, by the board itself: the pickup filter hides cards from an actor
that already holds its cap of live leases, and a claim that named a card
past the cap answers `BUDGET` (05-pickup). The cap belongs to **agents**;
a human is not a runner, so the question is not asked for one at all —
inventing a default there would refuse a person for a limit no doc names.
The per-agent override is the `agents.config` column the filter reads; the
control plane that **writes** that snapshot arrives at M2, so until then
the system default is the effective cap of every agent.

Repository-side constants, same mechanism and the same key/default/meaning form,
but a **third scope**: the `doc_drift` group is read by a process that holds no
database (`python -m kabanai.tools.doc_drift`, the mirror rules below), so the
`projects.settings` layer of the chain is not reachable from it and a per-project
value would be a default no reader exists to see. The group therefore sits on
`SystemSettings`, which is what `SYSTEM_GROUPS` means for it: the system read keeps
it, the project read cuts it, and both closed models still refuse an unknown key.

| Key | Default | Meaning |
|---|---|---|
| `doc_drift.manifest_path` | `docs/ru/TRANSLATION.md` | the ledger: its first table names what is mirrored, its second names what is deliberately not — the only exception list there is |
| `doc_drift.card_command` | `uv run kabanai card add` | the invocation printed on drift; the runner is part of the string because how a shell reaches this verb is not the reader's to assume |
| `doc_drift.card_project` / `card_actor` | `kabanai` / `lliopox` | refs the printed command must carry to be runnable at all (`card add` requires both); they name board identities, so they are settings rather than literals in the tool |
| `doc_drift.card_label` | `docs-ru-sync` | the label the sync card is opened with, and the label a translation card is recognized by |
| `doc_drift.card_min_level` / `card_domain` / `card_priority` | 1 / `docs` / 2 | what the opened card asks of a taker: re-translating prose is a level-1 job in the `docs` domain, so the sync card does not sit in a queue nobody can enter |
| `doc_drift.card_title` | `{label}: {manifest}` | the title the machinery hands the sync card, with `{label}`/`{manifest}`/`{count}`/`{items}` filled in — a setting for the same reason `guidance.infra_fix_title` is: the checker used to build it in code, and a card list that shows only titles then says nothing about which document is behind. The default names the **ledger** rather than the drifted files, because a title that enumerates paths outgrows `limits.title_chars` however many files drift; that bound is the shape of the default, not a cut, and a template an operator widens past the cap is a refusal of the checker's own (named message, non-zero exit, nothing half-printed) — the board answers `BUDGET` for such a title at `card add`, so printing one would print a card nobody can open. The cap is read as `ProjectSettings().limits.title_chars`: this reader holds no project row, so the layer it sees is that model's default; a lower layer of the deep-merge chain that narrows `limits.title_chars` (a system config writing `title_chars = 7`, as `tests/test_settings_chain.py` shows) can answer `BUDGET` at `card add` to a title this reader printed under the default's 80, and the setting an operator moves is `doc_drift.card_title` |
| `doc_drift.card_description` | `{items} — read against {manifest} by the doc-drift checker; re-check with {checker}.` | the description the machinery hands the card it opens, with `{items}`/`{manifest}`/`{checker}` filled in — a setting for the same reason `guidance.*` is: no module holds a literal prompt string |

Service-side constants, same mechanism and the same key/default/meaning form,
but a **fourth scope**: the translation service's own deployment
(`services/kabanai_translation/`, 09-external-work) reads a host-side TOML —
the service holds no database (the wrapper precedent: the jobs REST routes
only), so its keys are not in the `projects.settings` deep-merge chain and no
board read answers them. The closed model is the service's `config.py`; the
config path is the argument, else `KABANAI_TRANSLATION_CONFIG`, else
`~/.kabanai/translation.toml` — the deployment artifact
(`deploy/translation-service/`, the systemd unit template) names the path
env. The service's operational constants are the loop's pacing and its door:

| Key | Default | Meaning |
|---|---|---|
| `board.base_url` | — | the board's REST origin — where the `/jobs/translations` routes answer |
| `board.token` | — | the service's bearer: minted with the `jobs:translate` scope and at least one `project:` scope (06-jobs) |
| `poll_interval_s` | 30 | how long the loop waits after `NO_JOB` — the ordinary empty queue (06-jobs) — before asking again |
| `request_timeout_s` | 30 | the board door's per-request timeout |
| `provider_timeout_s` | 60 | the provider call's timeout — the model round-trip, slower than a board call |

The per-project translation settings (`translation.mode` / `model` /
`endpoint`) are **not** mirrored service-side: the claim answer carries the
project's resolved values (06-jobs), so the board's deep-merge chain stays
the single source of truth and no host-side copy can drift into the wrong
provider (KBN-94's recorded reading — the wrapper's `branch_prefix` mirror is
kept honest by `link_branch`'s refusal, and nothing on the board checks a
service's mode mirror, so the mirror is not shipped).

### Enforcement points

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
- **A refusal of the *store* is refused like a refusal of the board.** When the
  driver will not hand over its write lock within `database.busy_timeout_ms`,
  `core.db` translates the driver error into `BUSY` (06-conventions) carrying the
  timeout that expired — no traceback reaches a caller, and nothing is retried on
  the service's own behalf, because a second writer holding the lock is board
  state this service has not read. The status stays `REFUSAL_STATUS` (403): a
  per-code status map would be a second contract the docs do not name.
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
  expires dead leases and applies timeout routing, and returns dead
  translation-job leases to the queue (06-jobs, 09-external-work — the same
  machinery, KBN-93). No external cron in the server. A sweep the **store**
  refuses costs that tick, not the house: the task survives a `BUSY`
  (06-conventions) and its retry is the next tick,
  because a background task has no caller to run the "same call again" that
  code prescribes. The next tick is a **fresh sweep**, not a retry hidden
  inside one call, so the rule above still holds for every caller that does
  have one. What a missed sweep costs is visible on the board: the dead lease
  stays live, so its card stays held and unclaimable until a later tick gets
  the lock. Every other refusal ends the task rather than being swallowed:
  a house that looped quietly on a condition nobody named would hide the one
  fact an operator could act on.
- **One MCP door per server instance.** The door (server object + tool registry +
  its one ASGI app) is built when the app is built, never shared module-level: the
  SDK's session-manager `run()` is one-shot per instance (*verified*), so a second
  server over the same door dies. The door answers the whole configured
  `serving.mcp_path` inside its own ASGI app — the SDK registers a route at that
  path, plus the `/.well-known/oauth-protected-resource…` companion the
  authorization spec puts next to it — and the parent reaches it through **a route
  of its own** in the app's route list, never through a mount. That route answers
  **only those declared paths**, on exactly. Both halves are load-bearing:
  * `Mount(serving.mcp_path, door.app)` does not work. A `Mount` compiles
    `path + "/{path:path}"` (*verified*), so a `POST` on the exact configured path
    never reaches the child, and the child is then handed an empty remainder while
    its own route still expects the full path: `POST /mcp` answers `307`, the
    retried `POST /mcp/` answers `404`, and the SDK client reports
    `MCPError(-32601, 'Not Found')`. A mount works only when its prefix is a
    strict parent of the path the child declared, and for a single-segment `/mcp`
    that parent is `/`.
  * a catch-all at `/` is what the door used to be, and it is wrong twice over. It
    swallows any later route that Starlette has not already answered — the M3
    static mount first. And because a `Mount` answers before the Router ever sees
    the scope, it also reshapes the parent's **own** refusals: a `POST` to a path
    the app has under `GET` stops being the `405` about the route it really has and
    becomes a `404` about a route it does not, and a missing trailing slash stops
    being a `307` (*verified on the pinned versions).
  So the door is appended to the app's route list as a route that matches its
  declared paths exactly — no sub-paths, which is what makes "the door answers
  `serving.mcp_path` and nothing else" literally true rather than true only for the
  paths someone thought to test — and reports no match for anything else. The
  Router then keeps walking its own routes and keeps its own behaviour: partial
  match means `405`, `redirect_slashes` means `307`, and its not-found is the single
  answer the parent gives, which is also the seam the M3 static mount replaces
  (Stack above). The M3 static mount lands at that seam as a route of the same
  shape: it claims a `GET`/`HEAD` only when the path is the built page (`/`, when
  the build carries an `index.html`) or a real file under `serving.static_dir` —
  the ownership ask goes to `StaticFiles.lookup_path` itself, so the safe join is
  the framework's rule and not a second one able to drift from it — and reports no
  match for anything else, leaving the parent's `405`, `307` and not-found exactly
  as they are. The M3 board page is one screen with no deep links, so the
  skeleton builds no history fallback: a path no asset owns keeps the parent's
  `404`, and a missing asset stays a true `404` rather than an `index.html`
  wearing its content type. A page that needs deep links owes its own fallback
  reading when it is built. Being a route is also what keeps the door's session manager
  entered **exactly once**: a Router answers a `lifespan` scope through its own
  `lifespan` callable and never hands one to a route, and Starlette does not run a
  mounted sub-app's lifespan (*verified), so the parent's lifespan is the only
  place the one-shot `run()` starts — the invariant above, held by the framework
  rather than by a branch that could never run.
- The door's bearer is `authenticate` itself: `mcp/verifier.py` translates only the
  shape ("usable / not usable" → `401 invalid_token`), it does not re-implement a
  check (06-mcp-api: one service layer, `SCOPE_DENIED` stays a body, not a 401).
- One presentation of a bearer, one service call: `actors.service.present` answers
  the MCP `whoami` tool, REST's `GET /whoami`, and — the sibling of
  `kabanai token issue` — `kabanai token whoami --token <bearer>` at the terminal,
  which forwards that answer untouched so an actor working from a terminal can read
  the level a claim will be gated against, the domains that narrow `next_task` and
  its own live leases without a database door of its own. `scopes`, the per-project
  role, level and domains are facts about the **bearer**, not the name: an actor can
  hold several tokens with different scopes, so the verb presents the bearer it is
  given and never picks one of an actor's tokens to answer. The CLI has no header to
  carry a bearer, so the caller types it — visible in the local process list, a fact
  about the transport, not a new secret-handling concept — and the refusal
  `authenticate` gives the other doors, `UNKNOWN_TOKEN`, answers there too.
- **The board file is named once, explicit or anchored — never CWD-relative.**
  Every door into the store (`core.db`: `transaction`, `readonly`,
  `snapshot_board`) names the board in one place: `KABANAI_DB`, which the CLI's
  `--db` sets, names it explicitly, and with neither given the default is
  anchored to the installation — the checkout the running `kabanai` package
  itself lives in, its `data/kabanai.sqlite`, computed from the package's own
  location rather than the process's working directory. The same verb run from
  any working directory aims at the same board, because the anchor follows the
  package and not the process: a directory one merely ran from — a probe
  directory, a shell's cwd — cannot adopt a `data/` of its own. A second
  checkout of the project is a second installation and keeps its own board, and
  one that was never migrated answers `NOT_A_BOARD` (06-conventions) below
  rather than an empty store. This is not a config key: the `projects.settings`
  layer of the deep-merge chain lives inside the very board file this path would
  have to name, so the resolution has to happen before any config can be read.
  Opening a path that does not name a board — no file there, bytes that are not
  a SQLite database, or a SQLite file carrying no `alembic_version` table — is
  refused `NOT_A_BOARD` (06-conventions) with the path tried in `details`: the
  caller is never handed an empty store whose first lookup would answer
  `UNKNOWN_CARD` for a board nobody opened, and a read never creates the file or
  its parent directory as a side effect. Only the migration builds a board; no
  verb upgrades one to make itself answer.
- **SQLite pragmas are per connection.** `PRAGMA foreign_keys` is off by
  default for every new connection, so the pragma written at the top of the
  03 DDL shapes only the migration's own connection: it has to be issued where
  the server opens connections (`core.db`, write and read alike), or every FK
  in the schema is decoration. `journal_mode = WAL` is durable in the file and
  needs no repeat. The same "per connection, set it where the connection opens"
  rule applies to the lock wait: `database.busy_timeout_ms` is handed to the
  driver as the connection opens, not written as a pragma and not left at a
  driver default.
- **The MVP store is SQLite; the deployment store is PostgreSQL** (Stack above).
  Which driver is behind a query is a fact about the deployment, not about the
  contract: a lock the store will not hand over is answered with the same named
  code (`BUSY`, 06-conventions), with the same `details` and the same status,
  whoever raised it. What *recognizes* the condition is per driver, and the docs
  name that instead of smoothing it over: SQLite's DBAPI error carries no code for
  the condition, only wording, so `core.db` matches that wording against a named
  list, and that list is the one place a store migration adds the next driver's
  signal (Postgres has its own SQLSTATE for it, and its deadlock wording). The
  migration therefore **adds a mapping**; it does not move a behavior callers
  already depend on.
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
  (07-layout) — plus merge-order validation. Both doors read that ledger back
  through the same service call the `done` gate sits on — `get_branch` at the
  MCP door (06-tools) and `kabanai branch show` at the terminal, the sibling of
  `kabanai branch link` and `kabanai branch report` — so an actor can check what
  the close gate believes about a branch without a database door of its own. The
  read answers `card_branches` as it stands (one entry per linked branch, empty
  list for a card that linked none), and nothing in it reaches for a repository.
- **One card-edit path, ten named fields.** `cards.service.update` is the only
  function that writes a card's refiner fields, and both doors call it: the MCP
  `update_card` tool (06-tools) and `kabanai card update <key> --actor <name>`
  at the terminal, the sibling of `kabanai card add`. No table of the CLI's
  verbs and flags exists anywhere in these docs — 03-notes now states how one
  delimited entry is cut, but nothing lists the verbs — so the flag→field map is
  named here, once: `--title`→`title_en`, `--description`→`description_en`,
  `--acceptance`→`acceptance`, `--verification`→`verification`,
  `--pointer`→`context_pointers`, `--label`→`labels`, `--docs-notes`→`docs_notes`,
  `--priority`→`priority`, `--min-level`→`min_level`, `--branch`→`branch`. The
  repeatable flags keep the `card add` shapes (`id|text|verify`, `cmd|note`,
  `path|note`), and a list flag **replaces** the column it names exactly as the
  door's field does — naming two `--label` flags sets the card's labels to
  exactly those two. Both doors carry those four list columns as JSON **text**,
  the shape docs/03 stores and `get_card_raw` parses back into a list: the flag
  builds the same JSON text the door's field value holds (`{"labels": "[]"}`).
  A terminal flag cannot name a list that is given but empty,
  so clearing `labels`, `context_pointers`, `acceptance` or `verification` to
  `[]` stays the MCP door's: an asymmetry the board records rather than closes
  by inventing a `--clear`. There is no CLI-side level check, and that is the
  point of the verb: the transport builds the field dict and calls the service,
  so the 06-tools level rules are one guard for both doors and the two answers —
  the success body and the refusal — are comparable verbatim. `--domain` does not
  exist and `update` refuses `domain`: `domain` is the routing column 04-card-spec
  names, fixed when the card is created (`domain.default` unless the caller typed
  one), and `i18n` is the job queue's output. An edit that names no field
  is refused by the service with `MALFORMED_ARGUMENT` and the editable set in
  `legal`, at either door (06-conventions).

- **One flag path, one service call.** `kabanai card flag <key> --actor <name>`
  is the terminal sibling of the MCP `flag_card` tool (06-tools), and its
  grammar is named in 04-flags — repeatable `--set NAME=VALUE` and
  `--clear NAME`, one flag per entry — because a flag is not a field and the
  map above carries no flag. The verb converts spelling only (`true` and
  `false` become booleans, every other value travels as text) and holds no
  rule of its own: it builds the argument and calls `cards.service.flag`, the
  one writer of the `flags` column, so the human-only clearing of `needs_human`
  and every refusal — unknown key, non-boolean value, bad `risk`, damaged
  column — are that service's body verbatim at the terminal, and the success
  body is the door's body. Its `--clear` clears a **flag**, not one of the list
  columns above: `card update` still names no `--clear`, the recorded
  asymmetry stands over both verbs, and `blocked_by` is no exception —
  `--set blocked_by=<key>` travels through the same call to the link writer
  (06-tools), because a link is not a flag.

- **A card scan says which project it scans.** `cards.service.list_rows` and
  `list_stage` take a project (name or id, addressed as every other card read
  does) and `cards.repo.list_cards` / `distinct_labels` take a project id, none of
  them defaulted, so an unscoped scan cannot be built: it is a missing argument at
  the type gate, not a wide read at runtime — which is also what keeps the label
  vocabulary the `UNKNOWN_LABEL` refusal hands back (`legal`, `details.known`,
  06-conventions) inside the project the caller named (06-tools `list_cards`). The
  terminal keeps the grammar rule `kabanai card next` already has: `--project` is
  required, and an ask that types none is argparse usage text on stderr with exit
  2 — a grammar error, not a code of 06-conventions.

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

- **Translation service**: built (KBN-94, M5) at `services/kabanai_translation/`
  — stateless, N replicas, loop = `claim → translate (ollama/API per project
  settings) → post result`, against the served routes (06-jobs) and never
  against the board DB. The provider the loop maps onto comes from the claim
  answer's resolved settings (`translation.mode` api → the API provider,
  local → ollama, 06-jobs); a provider error posts the fail with its text and
  the board counts attempts (06-jobs) — the service never counts. Idempotent
  per `(card_id, lang, src_hash)`; dead workers handled by job-lease expiry —
  same machinery as card leases (03-ddl, 06-jobs). Its own deployment:
  `deploy/translation-service/` ships the systemd unit template and the host
  config template; the install shape follows.
- Same template for future consumers: native CI runner, embeddings/search,
  webhook fan-out.
- Server role stays thin: enqueue jobs (canonical hash changed, or explicit
  refresh), expose claim endpoints, validate and store results.

Installing the service is the administrator's (the KBN-92 receive-hook
precedent — a template artifact, never server code): copy
`deploy/translation-service/translation-service.service` to the unit
directory, copy `translation.toml` (next to the template) to the path
`KABANAI_TRANSLATION_CONFIG` names, and fill in the board door — the
service-side constants below are the keys it declares. The service holds no
state between runs (stateless, N replicas — the queue and leases serialize
them), so a second replica is a second unit with its own config.

**Documentation mirrors in a repository are repository work, not board work.**
The `docs/ru/` set this project keeps for itself is carried by its own cards,
because the board cannot help otherwise: it holds no repositories and runs no git
(07-layout), so a Russian paragraph falling behind the English is invisible to it
as a matter of construction. The repository carries the signal instead — a
manifest of English paths with the hash each mirror was translated from
(`docs/ru/TRANSLATION.md` here), and a checker that reads the English side only
and says which files are stale. **The checker is `kabanai.tools.doc_drift`** —
`python -m kabanai.tools.doc_drift`, run from the repository root, and it lives
under `tools/` rather than behind a board verb precisely because it makes no
service-layer call and must never be reachable from the server process (the layout
tree under "Modular monolith", above; 10-m0 keeps its verb set frozen). It answers
each row `synced`, `drift` or
`unrowed`; `unrowed` is the case the manifest states as a rule — "a new English
doc under `docs/` needs a row here" — without naming a reader for it. The manifest
is the only authority on what is mirrored **and** on what is deliberately not:
its second table carries the exceptions with their reasons, so no exclusion list
and no exclusion setting exists elsewhere. It also compares the fenced sql block
of a mirrored pair by name — the check `tests/test_migrations.py` used to assert,
which turned a developer's suite red over a file that developer is forbidden to
edit — and there it **reports**, because a lagging mirror is the designed state.
Drift is that report and not a gate: the process exits 0 whenever the pass
completed, drifted or not, and non-zero only when the checker itself failed (no
manifest, an unreadable manifest, a row it cannot parse, a `doc_drift.card_title`
that renders past `limits.title_chars`, or a `doc_drift.card_title` or
`doc_drift.card_description` naming a placeholder the checker does not fill — the
refusal names the setting, the placeholder asked for and the names that template
takes, never a bare `KeyError`). On drift it prints the
one `kabanai card add` invocation that opens the sync card — its title and its
description both spelled by the settings above — and **never runs it** —
a card is the board's to hold, the trigger is the repository's to pull. Opening the
translation card from that fact is **the user's wiring, not a board feature**:
a commit hook calling `kabanai card add` is enough, and a project that keeps docs
in several languages sets that up or accepts stale mirrors as its own choice. What
the board owns is the card machinery such a wiring would use (06-tools:
`create_subtask` left the declared boundaries when M2 built it, KBN-74), and
the translation *product*
feature of M5 is a different thing entirely — card text for agents, not repository
prose for humans.

## Security stance

- Agent tokens: sha256-hashed at rest, project-scoped, expiring, one per
  agent, rotatable from the UI.
- Git-host ACL mirrors the board's permission matrix: agent git accounts
  push only `kaban/*` (receive-hook, delivered at M4); `main` accepts
  pushes only from
  merge-capable accounts, and those merge only under a `request_merge`
  grant — executed by the wrapper, or by the agent itself in the
  runner-less MVP (07-merging). The board server itself holds
  no git-host credentials — only the agent hosts do (in the MVP, the
  developer's own git credentials).
- Devops execution is post-MVP, and what opening it means is shaped
  (KBN-95). The board's half already exists — measured, and walked on a
  repoless devops card by `tests/test_devops_card.py`: a success report
  must name every declared `verification` command before the attempt
  closes (`INCOMPLETE_VERIFICATION`, `modules/attempts/service.py`);
  `review_queue` entry refuses a report whose declared commands did not
  pass as reported (`modules/cards/service.py`); `risk=high` refuses an
  agent reviewer with `ROLE_REQUIRED` carrying `details.risk` — the
  human gate (`modules/reviews/service.py`, 02-reviews); and the
  reviewer re-runs the declared commands (07-gate). The host-side half
  ships as an artifact, never server code: `deploy/devops-allowlist/` —
  the agent CLI's permission-allowlist template (**targeted `sudo`**:
  specific commands in settings.json, never blanket root; the test
  suite's grep leg refuses a blanket line shipping in it) and the
  dedicated-unprivileged-user setup notes. The server never reads,
  installs or executes the artifact — the allowlist is consumed by the
  agent CLI on the host — and the pool shape is the one 05 already
  draws: devops pools differ only by `domains`, `allowed_tools` and
  concurrency (05-agent-configuration). A dangerous-command approval
  bridge (agent prompts surfaced in the web UI for human approve/deny)
  is the alternative/companion to static allowlists — candidate, not
  MVP (10). Full sandboxing out of v1 scope.

## Backups

`kabanai backup` → SQLite `VACUUM INTO` snapshot. Repos have their own
remotes; `runs/` transcripts are disposable by policy (documented as such).
