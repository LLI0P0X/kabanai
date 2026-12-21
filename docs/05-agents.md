# 05. Agents, leases, escalation

## Actor model

Humans and agents are both `actors`. A human claims and works cards through
the same lease mechanism as agents (in the UI; the lease just has a longer
TTL and no heartbeat). Levels gate **agents**; roles gate **humans**:

| Human role | Powers |
|---|---|
| `owner` | everything, incl. project settings, token issuance |
| `maintainer` | all stage moves, merges, review, settings except members |
| `member` | claim cards, move own cards, comment |
| `viewer` | read-only |

The `owner` is the human named when the project is created (`project add
--owner`); every other human joins the project as `member`, or with the role
named when they were added. Roles are assigned by the server — an agent's own
claim of a role is never trusted (nor is its claim of a level).

## Agent levels

| Level | Typical profile | Allowed |
|---|---|---|
| 1 | small/cheap model, narrow skills | claim `ready` cards with `min_level ≤ 1`; complete attempts; comment; propose split via `flag_card(suggest_split)`; devops execution if in pool |
| 2 | stronger model, broader repo knowledge | all of L1 + enter `refinement` (split, write spec, create branches), perform `in_review`, merge, `record_review` |
| 3 | architect agent / human maintainer | risky cards (`risk=high`), re-leveling disputes, infra config changes |

MCP enforces levels server-side; an L1 agent calling `record_review` gets
`LEVEL_REQUIRED`, never a silent pass. The review service behind that call
landed with M2 (KBN-73), so the boundary answer is spent and the gate above is
the one the door gives (06-tools).
`project_members.level` overrides the agent's global default per project.

## Task pickup algorithm

An agent calls `next_task()` (itself over MCP in the MVP; through its
runner once the wrapper exists). The server selects, in this order:

1. filter cards: `stage=ready`, `project` ∈ token scopes,
   `min_level ≤ agent_level_in_project`, `domain` ∈ member domains,
   agent has fewer live leases than its effective
   `max_concurrent_attempts` (default 1 → one card at a time). Capacity is a
   **filter here, not a refusal**: an agent at capacity is not offered a card,
   so `next_task` answers `NO_TASK` like any empty queue does. `BUDGET` is the
   right answer only where the caller *named* a card (`claim_task`) — a pick
   that named none has nothing to refuse;
2. exclude cards with unresolved `blocked_by`, cards with `needs_human`,
   and cards whose failure routing parked them pending infra fix;
3. sort: `priority` asc, then `created_at` asc (FIFO within priority to
   prevent starvation);
4. return top card **and atomically create the lease** (attempt row).

A **paused** agent is excluded actor-side (docs/08 Agents: "pause (excluded
from `next_task`)"; KBN-91): its `next_task` answers `NO_TASK` like an empty
queue does — the capacity filter's shape from step 1, never a refusal of the
queue caller. The exclusion bites where the runner loop polls: the manual
variant `claim_task` names its card and is not excluded (KBN-91's recorded
narrower reading). Humans carry no `agents` row, so the exclusion never fires
for them.

`claim_task(card_key)` is the manual variant; same atomicity. The claim
statement uses an immediate transaction + a guard (`WHERE NOT EXISTS live
lease for card`) so two agents racing always produce exactly one winner —
the loser gets `ALREADY_CLAIMED` with the current assignee **name** (06-tools).
The word *immediate* is not decoration: SQLite grabs its write lock lazily, so
a guard evaluated outside the write transaction can pass twice on the same
card, and no index can catch it afterwards (09-enforcement). The proof of this
rule is a test with two claimants racing for real, which is 10-M1's fourth
acceptance line — not a code review note.

## Leases

| Parameter | Default (project-overridable, 09-config) |
|---|---|
| Lease TTL (agent) | 45 min — `lease.agent_ttl_min` |
| Lease TTL (human) | 7 days — `lease.human_ttl_days` |
| Heartbeat | explicit at M1: `heartbeat` refreshes `lease_expires_at = now + TTL`, `heartbeat_at` recorded, and only the actor that produced the attempt may refresh it. "Any MCP call refreshes automatically" is the runner wrapper's duty — the wrapper lands past M1, so until then a worker that goes quiet is closed by lease expiry, not renewed behind its back |
| Staleness | no renewal cap, but an attempt older than `lease.stale_factor` (default 3) × TTL triggers an event + `needs_human` if still leased |

Expired lease → attempt `status=expired`, auto-debrief (class `timeout`,
summary taken from `guidance.timeout_debrief` — the one place that string
lives, 04-debrief and 09-config; usage filled from runner stats once the
wrapper exists), card back to `ready`, `assignee_actor_id` cleared. In the
runner-less MVP this is the only closure backstop (see MVP section below).
Housekeeping runs on a **server** tick (`housekeeping.tick_s`, default 30 s
— server-scoped, because it must work in the runner-less MVP); no cron
required.

### The three moments of a lease

A lease has **three moments**, and the verbs answer differently at each of them.
The middle one is easy to write as if it did not exist. It exists, and it is the
longest of the three.

1. **Live** — `status='leased'` and `lease_expires_at` in the future (03-notes).
   `heartbeat` renews it; the claim guard and the stage guards see it.
2. **Dead and not yet swept** — the stamp has passed and the row is **still**
   `status='leased'`, because nothing but the sweep flips it. The window lasts
   exactly as long as the server has been down: the sweep *is* the server's own
   tick (`housekeeping.tick_s`), so a board that is off for a day leaves every
   lease it held standing in this window for a day. A worker whose lease died and
   who comes back to finish its card is standing in it, and what it meets is:
   `heartbeat` answers `STALE_LEASE`; `claim` on that card answers `ILLEGAL_MOVE`
   naming the stage it is in, and never `ALREADY_CLAIMED`, whose body names a live
   holder the caller could wait for; a stage move out of `in_progress` belongs to
   the actor that recorded the last attempt and to nobody else (02-rules); hand
   `release` (`attempt release`, a human verb) asks the attempt row's `status` and
   not whether the lease is live, so it still abandons the row, sends the card
   back to `ready` and clears the assignee, and attributes its move to the
   producer. What it settles in the registry is the rule "The close ends the
   working state" below states for the closes the holder files itself, through
   the same settle those closes call: the producer goes `idle` unless it holds
   a lease that is still live on a card other than the released one — so a
   release here leaves a producer still `working` on another card's live lease.
   What the window leaves open is the thing the board most needs from
   that worker: it may **close its own attempt or file its own debrief**, and that
   report routes the card (02-routing).
3. **Swept** — `status='expired'`, and only now the effects above: the auto
   `timeout` debrief, the card back to `ready`, the assignee cleared, the producer
   offline.

The order is the point, and it is not a race the board closes by refusing the
worker. The sweep infers the one failure class silence permits — `timeout` — so a
report that arrives *before* the sweep is not a competitor to turn away: it names a
class someone actually saw, and refusing it would route the card on a fact the
board made up. Nor can the sweep double-count that report: `dead_leases` selects
rows whose `status` is still `leased`, so an attempt a late close completed, a late
debrief failed, or a hand `release` abandoned is never swept afterwards — **one
closure and one budget count per attempt**. Waiting for a close, a release or the
sweep, in that order, is the intended state of a board whose server is down; the
window is not a stranded card, and no path re-opens the claim inside it.

### The close ends the working state

A lease has one ending that is not the sweep's: its holder closes the attempt with its
own report from moment 2 above — by `complete_attempt`, or by `post_debrief`. **Every**
close the holder files itself settles two things, and they settle with the close itself,
never in a later pass:

- **when an attempt closes, the actor that produced it is no longer working unless it
  holds a lease that is still live**, on a card other than this one;
- **the card it worked on no longer names it as assignee** (03-notes: the mirror),
  whatever verdict the attempt carried.

*Still live* is the predicate of moment 1, not the shape of the row: since the middle
moment exists, a row can sit `status='leased'` with a stamp already passed, and that is
no reason to keep an actor `working` — the lease is the sweep's to bury, and an actor
held `working` on it would strand the registry on a lease about to be taken away. An
actor whose only other lease is dead goes `idle` at the close, and the sweep still owns
its `offline` later.

A hand `release` is not a close the holder files itself, but it settles the same two
facts through the same settle: moment 2 above names what it does to the row and the
card, and this rule is what it does to the registry. One settle behind the two closes
and the hand release is the point — a duplicated guard is how two writes of one column
drift.

The completion close moves no stage (02-rules leaves stage moves to their own rules), so
a card may legitimately sit `in_progress` with no assignee between that close and the
move that follows. The debrief close moves the card, but by `failure_class` and not by
the settle (02-routing): the routing's move is the routing's, and the settle runs beside
it in the same transaction, so the card stops naming its producer whatever stage the
routing sent it to. And only agents carry a status (03): a human's close settles the
mirror and nothing in the registry.

Nothing waits for the sweep to finish either job. The sweep selects rows whose `status`
is still `leased`, and a row the holder's own report closed is no longer `leased`, so an
actor that filed its own debrief would otherwise be left `working` on a card that still
named it as assignee — these two facts settle at the close or not at all.

## Attempt budgets (repeat)

Per card: `escalation.attempt_budget_per_level` (default 2) failures per
level → raise `min_level`; above max agent level →
`needs_human`. See 02 for the failure-class routing table. Neither the
agent nor any future runner special-cases this — the server simply stops
offering the card to under-leveled agents. This keeps the budget logic in
one place. Attempts a human produced never feed the ladder (02): a human has
no level to be escalated to.

## Runner wrapper contract (target state — MVP runs runner-less, see below)

The agent session itself is unreliable (crash, model forgets, context
blowup). Once the wrapper exists, it — not the agent — is responsible for:

1. **Git — all of it, locally**: maintain a per-project clone on the agent
   host (`~/.kabanai/repos/<project>.git`, remote = the project's git host),
   fetch before the attempt, create the attempt worktree
   (`worktrees/<KEY>-<attempt6>/`) from the card branch, inject the
   `prepare-commit-msg` hook, push the branch at attempt end, execute merges when the
   board grants one (07-merging), and report branch state (status + head sha)
   to the board ledger. The board server never touches git (07-layout).
2. **Skills sync**: pull `skills` rows for the project (shared + project),
   write to the worktree `.claude/skills/`, compare by `sha`.
3. **Session spawn via driver** (section below): headless agent CLI with an
   MCP server entry pointing at the board, scoped token in env, card id
   pinned, card payload (04) as the initial prompt.
4. **Guaranteed close**: on any exit, if no debrief was posted, the wrapper
   posts one itself — exit code, changed files (`git status/diff` against
   base branch), usage parsed from the agent's JSON output, class `other`
   or `timeout`. A session must never end without an attempt closure.
5. **Transcript**: save raw session output to `runs/<date>/<card>-<attempt>.jsonl`,
   put the path in `pointers`. Never inside the board DB, never inline.
6. **Heartbeat**: wrapper touches the lease at least every
   `worker.heartbeat_min` (default 10) even if the agent makes no MCP calls.

The agent is *allowed* to call `post_debrief` itself with a richer
summary — the wrapper only fills gaps the agent left. First debrief wins,
and the board's closed-attempt semantics are what enforce it: a second
`post_debrief` on a closed attempt writes nothing for the same
`failure_class` and answers `ILLEGAL_MOVE` otherwise (06-conventions), so
no filing can add fields to a debrief already stored. The wrapper's
`{"auto": true}` fields therefore ride on **its own** filing, made only
while the attempt still reads `leased` in the history; an agent's debrief
that already exists is never replaced and never appended to.

## Session driver (the shim)

The wrapper never assumes a specific agent CLI. A driver interface isolates
it — and this is where a small custom shim lives if one is needed:

- **inputs**: initial prompt, workdir, MCP config, env (scoped token),
  budgets from project settings, permission profile, and the per-stage model
  override the project's settings chain names (docs/09 `models.in_progress` —
  the stage the wrapper's spawn rides; unset, the CLI's own default answers);
- **outputs**: result JSON (usage, cost), transcript file path, exit status;
- **live stream** if the CLI supports it (`--output-format stream-json`),
  otherwise end-only JSON.

`claude-code` is the reference driver: `claude -p` headless, MCP config
passed on the command line (or via `.mcp.json` in the checkout). For
analogs that cannot ingest MCP config or report usage, the driver shells
out to a **thin custom shim** (a small script/fork kept deliberately tiny):
it may only adapt interfaces — config emission, usage translation, stream
framing — and must never talk to the board itself; all board interaction
stays in the wrapper. Driver selected per runner (TOML `driver` key,
snapshotted into `agents.driver`): `driver = "claude-code" |
"custom:<path>"`.

**Deferred:** v1 ships the direct `claude -p` path only; shims for analog
CLIs land when an analog is actually adopted.

## MVP: runner-less mode

Until M2 the wrapper simply does not exist. The loop still works because
the **server** owns everything that matters:

- a human starts the session (interactive Claude Code or `claude -p`) in
  their own checkout, with `.mcp.json` pointing at the board and a scoped
  token in env;
- the agent claims via `next_task`/`claim_task`, does its own git in the
  terminal (07-mvp), and is *obligated* to close the attempt itself
  (`complete_attempt` / `post_debrief`);
- **the backstop is lease expiry**: session dies or forgets → housekeeping
  expires the lease, applies `timeout` routing, card returns to `ready`.
  Until the wrapper arrives, this is the *only* guaranteed closure path —
  fine for supervised use, insufficient for unattended fleets, which is
  exactly why the wrapper is M2's core piece;
- usage accounting best-effort (fields stay empty if nobody fills them);
- the board's git ledger is fed by the agent's own
  `link_branch`/`report_branch_state` calls — trust-based, see 07-mvp.

## Agent configuration

Per-runner config file (`agents/<name>.toml`), mirrored into `agents.config`
at registration:

```toml
name = "kaban-dev-1"
level = 1
projects = ["proj_kabanai"]        # token scopes must match
domains = ["code", "docs"]
model = "claude-sonnet-5-5"
effort = "medium"
driver = "claude-code"             # session driver (05-session-driver), snapshot → agents.driver
max_concurrent_attempts = 1        # overrides worker.max_concurrent_attempts for this runner
allowed_tools = ["Bash", "Read", "Edit", "Write", "mcp__kabanai__*"]
```

Devops executor pools (post-MVP, not planned for start) differ only by
`domains = ["devops","infra"]`, `allowed_tools` including server access,
and `max_concurrent_attempts` set > 1 here (ops tasks are often just script
runs) — the per-runner key overrides the `worker.max_concurrent_attempts`
system default, which is what the pickup filter reads. When devops execution opens, the intended permission model
is the agent CLI's own allowlist: targeted `sudo` entries for specific
commands (settings.json), never blanket root — plus, later, the
web-approved dangerous-command bridge (10-candidates). **Host choice is
left to the user**: the runner/agent may sit on the target machine, or the
agent may ssh to it from wherever it runs — the board never dispatches
sessions (07-devops).

## Human escalation UX

When a card gets `needs_human`: event in feed → UI shows it in a dedicated
"Needs human" overlay (filter, not column). Humans see the full chain:
latest debriefs, transcripts, diffs. They can: re-spec and push back to
`refinement`, lower `min_level` after splitting themselves, or claim it.
Lowering `min_level` does **not** wipe the history: the budget counts the
counted outcomes since the card's last `card.escalated` event, per level
(02-budget, 03-notes), so a hand-lowered card can escalate again on its very
next failure — which is the point, since the ladder exists to stop the same
model retrying the same spec. Nothing clears that window, and no roadmap item
promises one; a human who wants a different outcome changes the card (a fresh
`refinement` pass, a split), which is what actually changes the next attempt.
