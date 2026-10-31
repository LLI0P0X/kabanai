# kabanai — implementation brief

You are implementing **kabanai**: a kanban board where AI agents are the
primary workers and humans are the escalation layer. Read the docs first —
they are the source of truth and were written deliberately. This file is the
handoff: what to build, in what order, and which rules are non-negotiable.

Two files carry the rules, and the split is deliberate: **`CLAUDE.md` is the
general working agreement of this repository** — it applies to whoever opens it,
whatever the task — and **this file is the expanded brief for one milestone**.
Where they overlap, `CLAUDE.md` states the standing rule and this file adds the
detail of the current pass. That split is a temporary arrangement: it exists
because a session's context is assembled by hand today, and it goes away once the
board's own card payload (04) can carry the context a session needs. If you find
the two in conflict, `CLAUDE.md` wins and the conflict is a defect to report.

## 0. How to work

1. Read `CLAUDE.md` first — the standing working rules for this repo, including
   the rule that translation directories are not yours. Then, in this order:
   `README.md`, `docs/01-overview.md`, `docs/02-lifecycle.md`,
   `docs/03-data-model.md`, `docs/04-card-spec.md`, `docs/05-agents.md`,
   `docs/06-mcp-api.md`, `docs/07-git-integration.md`, `docs/08-web-ui.md`,
   `docs/09-architecture.md`, `docs/10-roadmap.md`. `docs/ru/*` are translation
   mirrors carried by their own cards: never read them for answers, never edit
   them. English is the authority. `docs/ru/TRANSLATION.md` is the ledger of
   which English bytes each mirror was translated from — you may read the rule
   written there, not the mirrors. Both RU couplings are read by one checker, not
   by your test suite: `uv run python -m kabanai.tools.doc_drift` answers every
   mirrored original and compares the `docs/03` ↔ `docs/ru/03` DDL by column and
   index name, and it **reports** — exit 0 with drift present — so a `docs/03` DDL
   change never leaves you a red test you are forbidden to fix (§7).
2. **Docs win over your preferences.** If you disagree with a design decision,
   do not silently deviate: change the doc, then the code, in one commit, and
   say so. Never leave code and docs contradicting each other. When you amend a
   doc, name which kind of amendment it is — a hole filled, a contradiction
   fixed, or the spec moved to fit the code (the last one belongs in the commit
   body, because it is a design decision, not a correction).
3. **The tree is not empty.** M0 is merged and most of M1 is too — read
   `git log --oneline` and the code that already exists before writing your own,
   and extend it rather than re-shaping it. The working tree is shared with other
   sessions: check `git status` before you stage, use explicit pathspecs, and
   never commit files you did not edit.
4. Build **M0, then M1, then stop** and report (see §5). M2+ are described in
   `10-roadmap.md` but are out of scope for this pass unless told otherwise.
5. Everything you add must be covered by a test. No "will test later". A test
   that asserts the *rule* ("exactly one winner", "never truncates") is worth
   more than one that asserts the shape of a helper's return.
6. Russian strings never appear in code, DB, API, or logs — the board speaks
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
  rules inside tool handlers. The MCP door's bearer is `actors.authenticate`
  itself; the SDK's verifier only translates "usable / not usable" into
  `401 invalid_token` (docs/06: two doors, one service layer).
- **SQLite concurrency is part of the design.** A read-then-write path (a claim)
  opens its write transaction **immediately** (`BEGIN IMMEDIATE`) and re-checks
  its guard inside that transaction; `PRAGMA foreign_keys` is applied to every
  connection `core.db` opens, not just the migration's. "At most one live lease
  per card" is not expressible as a unique index — a dead lease keeps
  `status='leased'` until housekeeping flips it (docs/09-enforcement).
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
  Pydantic v2 + `pydantic-settings`, official `mcp` SDK **2.x** (the class is
  `MCPServer` — 2.x renamed `FastMCP`; streamable HTTP, one door per app
  instance, the parent app mounts it and the parent's lifespan enters its
  `run()`), `sse-starlette` for SSE. `docs/mcp-sdk-2.3.0-recipe.md` is the
  verified wiring record for that version — a record, not a spec: re-check it
  against the installed package before trusting a signature. `uv` for env/deps,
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
loser gets `ALREADY_CLAIMED {assignee, expires_at}`, and `assignee` is the
holder's **name** — an agent reads a name, and no MCP tool takes an actor id.
Capacity is a **filter** on `next_task`: an actor at its
`max_concurrent_attempts` is not offered a card, so that call answers `NO_TASK`
like any empty queue; `BUDGET` is right only for `claim_task`, where the caller
named a card. Refresh is **explicit at M1**: `heartbeat` moves
`lease_expires_at` and records `heartbeat_at`, and only the actor that produced
the attempt may move it (`NOT_LEASE_HOLDER`); a call about a dead lease answers
`STALE_LEASE`, never a renewal. "Heartbeat = any authenticated MCP call" is the
runner wrapper's duty, and the wrapper lands at M2 — until then a worker that
goes quiet is closed by lease expiry, not renewed behind its back. TTL from
settings (`lease.agent_ttl_min` 45, `lease.human_ttl_days` 7, no renewal cap);
an attempt older than `lease.stale_factor` (3) × TTL gets an event and
`needs_human` if still leased. A **server-side** housekeeping task (tick
`housekeeping.tick_s` = 30 s — server-scoped, not `worker.*`, because it
must work in the runner-less MVP; asyncio, no cron) releases expired
leases, returns the card to `ready`
and writes an auto debrief with `failure_class=timeout` and the `summary` read
from `guidance.timeout_debrief` — written **onto the attempt row** it closes
(`failure_class`, `summary`), with `attempt.expired` / `attempt.debriefed` event
rows as the feed copy of that same fact. A debrief that exists only as an event
row is a defect: the next query that asks for debriefs will not find it.

**Attempt budgets.** `escalation.attempt_budget_per_level` (2) counted outcomes
per (card, level) → raise `min_level`; above `levels.max_agent_level` (3) →
`needs_human`. The counted set has **two legs**, read since the card's last
`card.escalated` event: an attempt whose `status` is `failed | expired |
abandoned`, **or** whose `outcome` is `failure | partial` — the code names both
lists (`attempts.models.COUNTED_STATUSES`, `COUNTED_OUTCOMES`), and docs/03
states the predicate. **Plus** `review.done` events with `verdict:'fail'`: a
failed review creates no attempt row but carries `attempt_id` and is counted by
the same query. Never write this as `outcome != 'success'` — the column is NULL
while a lease is live and when an attempt was closed without a verdict, and SQL
compares NULL to anything as unknown, so exactly the rows you meant to count
escape. Nothing un-counts a `partial`. Attribution is the actor's **current**
level (`project_members.level`, else `agents.level`): attempts are not stamped
with the level they ran at — an accepted M1 imprecision whose honest fix is a
`level` column on `attempts` plus a migration, not a quiet workaround. And
lowering `min_level` does **not** reset the count: only an escalation opens a
new window. Agents may only raise `min_level`.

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

**Branch ledger.** `card_branches(card_id, branch, base, status, head_sha,
reported_at)` — the column is `status`, not `state` — with
`open → pushed → merged | abandoned`, always from reports (`link_branch`,
`report_branch_state`). `cards.branch` is the convenience mirror. The `done` gate
refuses a card with no merged branch row, **except** a card labeled `spike`, for
which the gate reads "no branch row recorded" (docs/02-rules, 07-branch-policy).
Merging is *authorized* by the board and *executed elsewhere*. At M1 there is no
authorization to wait for: `request_merge` is installed and answers
`NOT_IMPLEMENTED` until M2 (docs/07's MVP trust model), so a `merged` row is the
session's own report and the stop is the review gate plus a human reviewer.
Report `merged` only when that sha really is an ancestor of the default branch
(`git merge-base --is-ancestor <sha> main`) — a card closed on a branch nobody
merged is the most expensive lie this board can carry, precisely because the gate
trusts the report.

**Repo layout facts** (`worktrees/`, `runs/`, per-attempt worktree, commit
convention `kaban(KBN-42): …` + `Kaban-Attempt:` trailer) live in the docs for
M2. Only the commit-convention text belongs in MVP docs/seed material; the
server never runs git.

## 4. Scope of this pass

### Where this pass stands — read before the scope prose

M0 is merged, and so is the walk it was meant to prove:
`docs/m0-cli-drive-through.md` records it, including the one place where the
board and the git history disagree. The live queue is a query, never a paragraph
written into a file: `uv run kabanai card list --project kabanai --stage ready`
answers who is waiting, and `git log --oneline` answers what has landed in
`main` since this file was last written. `docs/10-roadmap.md` states what each
milestone owes and is not a record of which have landed, and a card row carries
no milestone column (`card list` filters by project, stage, domain and limit
alone). Landing is a commit and stage is a row, so treat any milestone total
written into a file as a claim to re-check before you believe it.

The door is served, and you can read that off the tree rather than trust the
sentence: `backend/kabanai/main.py` imports `Door` from `.mcp`, and
`create_app()` appends `_DoorRoute(door.app, door.paths)` as the parent router's
**last** route, so a bare `POST` on the path the door declares (`serving.mcp_path`)
reaches it while every REST router keeps its own `405` and its own slash
redirect. `git log -S'from .mcp import Door' -- backend/kabanai/main.py` names
the commit that put the import in `main`: `25cbb26`, worked as KBN-10. Its review
pass `ee4017e` replaced the `Mount` that commit wrote with the route it is now:
a `Mount` at a declared path answers a bare `POST` with a `307` the client cannot
follow, and a catch-all `Mount` at `/` puts the door in front of every route
added after it. Read `_DoorRoute`'s docstring before touching the composition
root — both halves of that mistake are written there — and `tests/test_mcp_door.py`
holds the behavior.

The KBN-1 story is history now, and history is why it is still worth reading
before you write anything. The board closed KBN-1 on a `branch.reported` row that
said `merged` at `d94f34dd1e56d97f43bb82c4a6c1d615f99b3fcc`;
`git merge-base --is-ancestor d94f34dd1e56d97f43bb82c4a6c1d615f99b3fcc main`
answers exit 1, so the card sat `done` on a merge that never happened. Nothing in
the code lied — the `done` gate reads the ledger and the ledger believed a report
(`docs/07-git-integration.md`, "MVP trust model"). That row now reads
`abandoned` at the same sha, re-reported on 2026-10-29, and no branch of this
checkout carries it: `git branch -a --contains <sha>` comes back empty. The
mount KBN-1 owed arrived with KBN-10 instead. That is the MVP trust model's cost
stated in advance, and it was paid once: verify a report you did not write
before you act on it, report `merged` only after the merge-base check, and
remember that the repair was a git act plus an honest report, never a doc edit.

What M1 still owes is the "Done when" of `docs/10-roadmap.md`, restated in this
file's M1 section below. Three of its clauses are already proven by tests here:
`tests/test_claim_race.py` (two claimants of one card, exactly one winner),
`tests/test_lease_expiry.py` (a dead lease returns its card to `ready` with an
auto `timeout` debrief) and `tests/test_debrief_routing.py` (a failure debrief
routes an under-specified card back to `refinement`). The clause nobody has run
is the human one: one manually started session — `.mcp.json` plus a scoped token
— claiming a `ready` card and closing the attempt end to end. Nothing in this
checkout starts the server for you: `uvicorn kabanai.main:app` is named in
comments and in no doc, there is no `serve` verb beside the `kabanai` CLI, and
`housekeeping` ticks only inside a running server process. And `git remote -v` is
empty here, so the roadmap's word "pushes" is literally satisfiable only in a
checkout that has one. None of that gap is a card's work: it is a hand-test, and
it is the first thing to run.

The scope text below is the original brief and still says "build M0, then M1";
where it describes something already merged, treat it as the spec that code has
to keep matching.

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
- CLI: one verb per service-layer call, the full set listed in `docs/10-roadmap.md`
  (`project add · human add · agent add · token issue · card add/show/move/
  comment/list/next · attempt claim/complete/debrief/heartbeat/release/current/
  history · branch link/report · events show`, plus `backup`) —
  `branch report <key> <branch> <status> [sha]` is the human-side writer of the
  branch ledger, without which the `done` gate is unsatisfiable before MCP
  exists. Branch verbs take `--actor`: the CLI has no bearer to present, so who
  acts is spelled out, and that is also why no MCP tool takes an actor argument.
- Events + module boundaries enforced from the first commit.
- **Done when:** a human moves one card through all 7 stages using only the
  CLI, events recorded, and a second project + second human appear with zero
  schema changes.

### M1 — agent loop (MVP core, runner-less)
- MCP endpoint (streamable HTTP) with the tools of `docs/06-mcp-api.md` needed
  for the loop: `whoami`, `next_task`, `claim_task`, `heartbeat`, `get_card`,
  `get_card_raw`, `list_cards`, `get_attempts`, `update_card`, `move_stage`,
  `complete_attempt`, `post_debrief`, `add_comment`, `flag_card`, `unlink_card`,
  `link_branch`, `report_branch_state`. Level checks are server-side, and the
  error codes are exactly the ones `docs/06-mcp-api.md` names: `NO_TASK,
  ALREADY_CLAIMED, ILLEGAL_MOVE, LEVEL_REQUIRED, NOT_LEASE_HOLDER, STALE_LEASE,
  UNKNOWN_CARD, BUDGET`, plus the codes that name an id instead of guessing
  (`UNKNOWN_ATTEMPT, UNKNOWN_ACTOR, UNKNOWN_PROJECT, UNKNOWN_TOKEN, SCOPE_DENIED,
  ROLE_REQUIRED, CONFLICT`) and `NOT_IMPLEMENTED` for the declared boundaries.
  `NO_JOB` is reserved for the job routes; nothing answers it at M1.
  Idempotency: `complete_attempt`, `post_debrief` and `heartbeat` are idempotent
  per `attempt_id`. `claim_task` is not idempotent *per attempt* — it names a card
  and returns an attempt id — and the two ways a claim is retried split by *who
  repeats it*: the actor holding the live lease gets **that lease** back (same row,
  no second insert, no second `attempt.started`), anyone else gets
  `ALREADY_CLAIMED` naming the live lease. What is forbidden is a claim that
  *creates* a second live lease. The mechanism is the live-lease
  guard re-checked inside the `BEGIN IMMEDIATE` write transaction; no unique
  index can stand in for it. `get_card` honors
  `include_debriefs`: default `limits.debriefs_in_payload`, `0` suppresses the
  section, values above the cap clamp to it — never a silent truncation of the
  payload itself.
  Tools that belong to later milestones (`split_card`, `create_subtask`,
  `record_review`, `request_merge`) are **registered** on the door and answer
  `NOT_IMPLEMENTED` naming the milestone: a client has to discover the boundary
  rather than guess that a missing tool is a bug. A boundary resolves no names,
  reads no board, checks no argument and writes nothing — and the level gate its
  table row declares is *not* enforced at the boundary, so an L1 `record_review`
  gets `NOT_IMPLEMENTED`, not `LEVEL_REQUIRED` (a refusal either way, never a
  silent pass).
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
KABANAI_DB=/tmp/kaban-verify/a.sqlite uv run alembic upgrade head
KABANAI_DB=/tmp/kaban-verify/a.sqlite uv run alembic downgrade base
KABANAI_DB=/tmp/kaban-verify/a.sqlite uv run alembic upgrade head
```

`KABANAI_DB` is the database path (`core/db.py`, default `data/kabanai.sqlite`).
Run the migration checks against a throwaway file: `data/kabanai.sqlite` is a
**live board**, and `downgrade base` on it erases the project's own task history
mid-milestone. Tests pick their own path the same way; a look at the live board
opens it read-only (`mode=ro`).

Plus these manual checks:
- `grep -rnE "subprocess|GitPython|dulwich|pygit2" backend/kabanai` → nothing
  that touches git. Use `-E`: in basic regex a bare `|` is literal, and the empty
  result it hands back will lie to you.
- Second DB insert path attempt (write another module's table from a foreign
  module) is not possible without going through a service.
- Fresh clone → `uv sync` → `alembic upgrade head` → CLI demo works.

## 6. Known open questions (do not decide alone)

1. Subtask sizing guidance in prompts ("one-session-sized" per model) — needs
   calibration runs. The key already exists (`guidance.subtask_sizing`, empty by
   default, `docs/09`), so the answer lands as a value, never as a string in a
   service.
2. Whether `verification` commands run in a container by default — decided
   before devops execution opens (M5). Not your problem now, but never couple
   the verification *record* to a specific executor.
3. Multiple agents on one card (plan/execute pair) — would be a second lease
   *kind*, not a schema change. Keep `attempts`/lease code free to express it.

## 7. House rules

- One card of work = one branch named per `git.branch_prefix` + card key, even
  for your own development. Commit convention `kaban(KBN-<key>): …`, with the
  `Kaban-Attempt: <id>` trailer and the `Co-Authored-By:` trailer the existing
  commits carry. Report branch state honestly: `merged` only for a sha that is an
  ancestor of the default branch.
- Keep `docs/` updated in the same commit as the code that changes behavior, and
  say in the commit body which kind of doc amendment it was (gap filled /
  contradiction fixed / spec moved to fit the code — the last one is a design
  decision and must be named).
- **`docs/ru/` is not yours.** Do not read it, do not edit it, do not "keep the
  translation in sync" — a mirror is carried by its own card, labeled
  `docs-ru-sync`, worked by an actor who writes the target language. Editing an
  English doc makes its RU copy stale, and that is the expected, reported
  outcome: `docs/ru/TRANSLATION.md` records the hash each mirror was translated
  from, so a changed English file is a *fact about a translation debt*, readable
  by anyone without reading Russian. Do not touch that ledger either.
- **A card that changes the `docs/03` DDL may be started.** The parity check that
  used to hold such a card is no longer an assertion in `tests/test_migrations.py`:
  the doc-drift checker (`uv run python -m kabanai.tools.doc_drift`) compares the
  English and RU fenced `sql` blocks by column and index name and **reports** a
  disagreement, exiting 0 even with drift present — drift is a fact about a
  translation debt, never a failed build (CLAUDE.md). The gate exists, it reports
  instead of failing, so a DDL card whose mirror lags ends with three clean gates
  and an owed `docs-ru-sync` card, which is another actor's work in the directory
  you may not enter. Never delete a parity check or weaken one to pass, and never
  translate a mirror to hush one.
- Stage with explicit pathspecs, never `git add -A`. This checkout is shared with
  other sessions: read `git status` before you stage and commit only the files
  you edited, so someone else's half-finished work never rides into your commit.
- No `TODO` without a card key or an issue reference.
