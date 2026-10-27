# 07. Git integration

## Principle

Not "fewest branches" but **short-lived branches**. Branches are the unit of
parallelism for a fleet of agents; the cost to control is branch *age*, not
branch *count*. The server knows every branch ↔ card mapping and nags about
stale ones.

## Branch policy

- Created **at refinement** by the refiner (L2 agent / human), registered via
  `link_branch`, written to `cards.branch`.
- Naming: `kaban/<KEY>-<slug>`, e.g. `kaban/KBN-42-upload-retry`.
  Slug from title, ≤ 4 words, lowercase.
- Base: project default branch (`main`) unless the card has an unresolved
  `blocked_by` card with its own branch → then base is that branch (stacked):
  `kaban/KBN-42-KBN-38-retry-streaming` stacked on
  `kaban/KBN-38-uploader-interface`. `card_branches.base` records it;
  merge order = topological order of that dependency graph.
- Blocker discovered **mid-work** (the common case): the executing agent
  calls `flag_card(blocked_by=<new subtask key>)` — an L2 agent may create
  the subtask itself, an L1 agent must have it created at `refinement` —
  then creates and registers the stacked branch. Card gets `blocked` via
  the link; the same agent may continue on the subtask if eligible.
- Branch deletion happens right after the merge push (by the wrapper at
  M2, by the merging agent in the MVP); the server only records the
  reported state. `card_branches.status` keeps history.
- Cards labeled `spike` (research) need no branch; output is a comment/doc.

## Execution layout — the board holds no repos

The server is a **ledger, not a git participant**: no clones, no git
subprocesses, no credentials to the git host. All git is executed on the
machine where the agent lives, against the project's git host directly —
by the agent's own terminal in the MVP (see MVP trust model below), by the
runner wrapper once it exists (05-runner):

- per-host clone cache `~/.kabanai/repos/<project>.git`;
- per-attempt **worktree** `worktrees/<KEY>-<attempt6>/` from the card
  branch; cleanup after attempt end (keep if uncommitted work exists, then
  `git stash` + pointer into `pointers.stash`);
- branch state reaches the board **only as reports** (`report_branch_state`,
  06): `open → pushed → merged|abandoned` + head sha; the UI flags cards
  whose reported state is older than their last attempt;
- consequences: agent hosts may sit behind NAT; a compromised agent host
  cannot move laterally from the server's filesystem; the git-host ACL is
  enforced at the host (receive hook: agent accounts push only `kaban/*` —
  installed at M4, 10) and mirrors the board's permission matrix.

`done`-verification and merge-order checks read the ledger. Optional
git-host webhooks (10-candidates) reconcile reporting gaps later.

**MVP trust model (runner-less, until the wrapper exists):** the agent
drives git itself — branch, push, even the merge after a `request_merge`
grant — from its own checkout via the terminal, and feeds the ledger by
calling `link_branch` / `report_branch_state` itself. Claude Code does
this natively; no wrapper is required. The board gates by **policy +
review, not enforcement**. The wrapper model above is what turns those
policies into enforcement at M2.

## Commit conventions

```
kaban(KBN-42): add retry with exponential backoff

Kaban-Attempt: 01J...   # attempt id trailer, machine-linkable
```

- Scope `kaban(<key>)` for board-driven commits. In the runner-less MVP the
  agent writes the `Kaban-Attempt:` trailer itself — the convention is part
  of what refinement puts into `docs_notes`/skills, and a missing trailer is
  a review nit. Once the wrapper exists (M2) it injects a
  `prepare-commit-msg` hook into the worktree that adds the trailer
  automatically — attribution then survives even sloppy agents.
- Force-push is forbidden (worktrees make rebase-into-branch conflicts rare;
  merge-base is updated by merging the base branch in, not rebasing, in v1).

## Verification gate

`complete_attempt(verification_results)` is what allows `review_queue`. In v1
results are **self-reported by the agent but re-run by the reviewer** — the
reviewer's first act is executing the card's `verification` commands on the
branch (cheap: they're on the card exactly so reviewers never improvise).
Divergence between reported and observed results is a review fail with class
`test_fail`, and repeated divergence for an agent is a red flag surfaced on
the agent page. A native CI runner — yet another external job-queue
consumer, never in-process (09-external-work) — is a post-M5 candidate
(10-roadmap).

## Merging — authorization on the board, execution elsewhere

- `request_merge` (06) is the gate: review passed, merge-capable actor
  (L2+ agent or maintainer human; `risk=high` → human only), and
  stacked-graph order — a card whose `blocked_by`/stack parent is not
  merged is refused.
- The grant returns the contract; the executor performs the sequence:
  `fetch → merge (no-ff, message "merge: KBN-42 <title>") → push main →
  delete branch → report merged + head sha`. In the MVP the L2 agent
  itself is the executor (from its own checkout, plain git); the wrapper
  takes this over at M2. Humans merge via plain git; the state still lands
  as a report (UI offers a "mark merged, sha" form for the manual case).
- No squash — the attempt-attributed commits are the audit trail.
- On the `merged` report: mark `card_branches`, resolve `blocked_by` links
  pointing at the card (re-evaluate children eligibility).

## Devops tasks

Domain `devops`/`infra` cards may have **no repo**: `context_pointers`
reference host paths / systemd units / terraform dirs in an ops repo, and
`verification` commands are the definition of done (`nginx -t`, `curl -sf
localhost/healthz`). **Where the work happens is the operator's choice, not
a board feature**: run the session on the target box, or let the agent CLI
reach the box over ssh itself (Claude Code does that from a plain
terminal). kabanai builds no session dispatch of its own.
`execution.targets: ["host:box1"]` in project settings only *documents* where
the work belongs and lets ops cards route to agents whose pool covers that
host. Same stages, same debriefs — an agent deploying a migration is
reviewed like code, with `risk=high` forcing a human.
