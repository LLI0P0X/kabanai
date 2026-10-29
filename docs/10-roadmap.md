# 10. Roadmap

Each milestone is independently useful; ship in this order. Acceptance
criteria are end-to-end behaviors, not "module X implemented".

## M0 — Skeleton (schema + CLI)

FastAPI app + CLI (console entry points) with the full 03 schema (all
multi-user columns and the external job-queue table present from the first
Alembic revision) and the settings model from 09-config (no magic numbers
from day one), CLI: add project/human/agent/token, create card, move
stage, list, and `branch report <key> <branch> <state> [sha]` — the
human-side writer of the branch ledger, which the agent's own
`report_branch_state` call replaces at M1. Without it the `done` stage gate
(merged branch in the ledger, 02) would be unsatisfiable by CLI alone. The
full M0 verb set is one verb per service-layer call — `project add · human
add · agent add · token issue · card add/show/move/comment/list/next ·
attempt claim/complete/debrief/heartbeat/release/current/history · branch
link/report · events show` — so a human by hand already has the moves an
agent will ask for over MCP at M1 (`card next` is `next_task`, `attempt
claim` is `claim_task`, `branch link` is `link_branch`). Branch verbs take
`--actor`: the CLI has no bearer to present, so who acts is spelled out.
Module boundaries (writes via services only, typed events) enforced from
this milestone.

**Done when:** a human drives one card through all 7 stages using only the
CLI (recording the branch report by hand), events recorded, and a second
project + second human exist without any schema change.

## M1 — Agent loop (MVP core, runner-less)

MCP endpoint + the pickup/claim/lease machinery, `get_card`,
`complete_attempt`, `post_debrief`, `link_branch`, `report_branch_state`,
`flag_card`, `unlink_card`, heartbeat, expiry housekeeping
(`housekeeping.tick_s`). `unlink_card` is in this list for a reason: the `env`
failure class writes a `blocked_by` row without asking anyone (02-routing), so
the way to *remove* a link has to ship in the same milestone as the code that
creates one (06-tools). Branch *creation*
and merging policy stay at M2 — M1 only ingests what the agent reports. No
wrapper, no translation, no devops: a human starts Claude Code
(interactive or `claude -p`) in their own checkout with `.mcp.json` +
scoped token; the agent does its own terminal git, feeds the branch ledger
itself, closes its attempt itself. **Lease expiry + auto `timeout` debrief
is the only closure backstop at this stage** — acceptable for supervised
use. The server contains no git code paths by construction.

**Done when:** one manually-started session claims a `ready` card, does
the work, pushes, self-reports and closes the attempt end-to-end; a seeded
underspecified card gets a failure debrief routing it to `refinement`; a
killed session's lease expires and the card returns to `ready` with a
`timeout` auto-debrief; two racing claimants on one card → exactly one
winner.

## M2 — Refinement, review, branching

**The runner wrapper lands here** (05 contract): driver spawn, clone cache
+ worktrees, push + state reporting, guaranteed closure with fallback
debrief — replacing the trust-based MVP git model; `request_merge` grants
are wrapper-executed.
`split_card`/`create_subtask`, branch-creation policy (who may create,
naming, stacked bases — `link_branch` itself ships at M1), stacked
branches, wrapper-executed merge (dependency-order check, branch cleanup,
state report), `record_review` with per-criterion verdicts, reviewer
re-runs verification, attempt budgets + `min_level` escalation +
`needs_human`.

**Done when:** an L2 agent refines a coarse card into L1-sized siblings with
branches and verification commands; an L1 agent completes one; an L2 agent
reviews, fails it once (notes visible in the next session's card payload),
then passes and merges it; a deliberately too-hard card escalates to
`needs_human` after exactly 2 failed L1 attempts.

## M3 — Human web UI

React board (TS, TanStack Query) + card detail + agent pages, SSE feed,
human claim / flag / split actions, needs-human overlay, **branch-staleness
badges** and the **mark-merged (branch + sha)** form (07-merging), translation
badges (display only — `translation.mode=off` still fine).

**Done when:** all escalation handling for M2 scenarios is possible in the
browser without the CLI; live lease indicators tick.

## M4 — Control plane

Skills library + runner sync, per-stage model config applied when spawning
sessions, costs dashboard, token rotation, agent pause, git-host
receive-hook restricting agent pushes to `kaban/*` (ACL mirror, M2 design
from 07-layout).

**Done when:** editing a skill in the UI changes agent behavior on the next
attempt (verifiable in transcript), and per-card cost is visible.

## M5 — i18n + devops + auth UI

**Each half of this milestone is optional and independent — build only
what is actually needed.** Translation service as its own deployment
(queue table + contract exist since M0): claim/complete loop, ollama/API
providers, stale badges real. Devops executor pool on a server host:
targeted `sudo` through the agent CLI's permission allowlist (09-security),
`verification` as definition of done, human review for `risk=high`.
Human login sessions (`auth_hash` finally used); invitations deferred
until needed.

**Done when:** a Russian-titled project feeds agents English-only payloads;
a devops card (systemd unit + health check) is executed by an agent on the
server and reviewed by a human from the browser.

## Post-M5 candidates (no dates)

**Object storage (S3-compatible) for transcripts** — `runs/` stay on agent
host disks until the volume or cross-host lookup makes it worth it (09),
**permission-approval bridge** (agent dangerous-command prompts → board
UI one-click approve/deny, 08-inbox) as the interactive alternative to
static sudo allowlists, native CI runner as another job-queue consumer
(verification executed independently of agent reports — never inside the
server process), git-host webhooks to reconcile the branch ledger,
optional read-only repo mirror + `search_code`, **board-driven ssh
dispatch — explicitly not planned** (the user decides where the session
runs; the agent CLI can ssh on its own, 07-devops), postgres port,
cross-project blocked_by UX polish, notification
channels (telegram / webhook on `needs_human`), replay tool for
transcripts, budget caps per project (kill switch when cost/day exceeded).

## Open questions (resolve before M2)

1. Subtask sizing guidance in prompts: what "one-session-sized" means per
   model in tokens of work — needs calibration runs on the real repos.
2. Whether `verification` commands run in a container by default (devops
   cards can be destructive) — decide before opening devops execution.
3. Multi-agent on one card: currently forbidden (one lease). Revisit if
   L2 "plan agent" + L1 "execute agent" pairs prove worth it — would be a
   second lease *kind*, not a schema change.
4. Correcting a branch report that turns out to be wrong. 07-branch-policy
   names `open → pushed → merged | abandoned` and says nothing about a branch
   whose recorded state git disproves afterwards. The board met exactly that
   on 2026-10-29: a card sat `done` on a `merged` row whose sha is not an
   ancestor of the default branch, and the repair was a second report saying
   `abandoned` — an act no passage authorises. Decide: may a report be
   corrected at all, must the correction carry a reason, and does it reopen
   the card or only write an event.
5. What a `merged` report does beyond the ledger. 07-merging promises that the
   report also "resolves `blocked_by` links pointing at the card". The build
   does not do it, and no milestone above claims it. Either the M2 merge
   machinery owns it — the reading M1 implements — or 07-merging stops
   promising it at M1.
6. `serving.mcp_path` is used exactly as given (09-config, 09-enforcement). A
   value without a leading slash moves the door somewhere nobody asked for,
   instead of failing at startup. Is a closed shape — starts with `/`, no
   trailing slash — a validation rule, and does a bad value refuse startup?
