# 07. Git integration

## Principle

Not "fewest branches" but **short-lived branches**. Branches are the unit of
parallelism for a fleet of agents; the cost to control is branch *age*, not
branch *count*. The server knows every branch ↔ card mapping and nags about
stale ones.

## Branch policy

- Created when its work begins and registered via `link_branch`, written to
  `cards.branch`: at **refinement** by the refiner (L2 agent / human) in the
  runner-less MVP, or at **attempt start** by the wrapper when the card carries
  no branch yet (M2, 05-runner).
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
- Cards labeled `spike` (research) need no branch; the output is a comment or
  a document. The `done` gate knows the label (02-rules): a spike with **no**
  branch row recorded closes like anything else, because a rule demanding a
  merged branch would make research impossible to finish and would push
  agents to invent a branch for nothing. Register a branch anyway and the
  normal rule applies to it — the label exempts the branch, never the
  reporting.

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

## The git-host receive hook — kaban/* as a boundary

The ACL bullet above (07-layout) names the mechanism — "receive hook: agent
accounts push only `kaban/*`" — and docs/09's Security stance states the same
boundary from the other side: `main` accepts pushes only from merge-capable
accounts (09-security). This section shapes what those two sentences name — the
hook's contract, the config it reads, and how an administrator installs it. The
board server runs no git (07-layout), so the hook is a **repository-side
artifact**, never server code: nothing under `backend/` executes it or spawns
git, and `tests/test_no_git.py` — the structural guard that reads the shipped
package — stays green because the artifact is not a `backend/` module. It ships
under `deploy/receive-hook/`, a top-level directory marking it a git-host-side
artifact, distinct from the repository's own hooks and from `backend/`.

The artifact is two files:

- `deploy/receive-hook/pre-receive` — a `#!/bin/sh` template, installed at
  `<bare-repo>/hooks/pre-receive` on the git host;
- `deploy/receive-hook/accounts.conf` — the account → capability mapping the
  hook reads.

**Contract.** A `pre-receive` hook reads the pushed refs from stdin, one
`<old> <new> <refname>` line per ref, and answers by exit code: `0` accepts the
push, non-zero refuses it, with the named message on stderr (git surfaces it to
the pusher as `remote: …`). A push is refused if **any** ref breaks a rule. Per
pushed ref the hook enforces the two boundaries docs/07 and 09-security name:

1. an `agent` account may push only refs under `kaban/` (07-layout); a ref
   outside it is refused — `main` included, since `main` lies outside `kaban/`;
2. `main` accepts pushes only from `merge` accounts (09-security). A `merge`
   (merge-capable) account is unrestricted: it may push `main`, `kaban/*` and
   any other ref.

The hook is the **account-level ACL layer**; the `request_merge` grant
(07-merging) is the board-side authorization above it, and the hook does not
check grants — only each account's push boundary. An unknown or missing account
is refused, never silently allowed.

**Account identity.** git does not hand a `pre-receive` hook the pushing
account — it arrives from the host's authentication (SSH key / HTTP credential),
exposed host-specifically. The hook reads it from `KABANAI_GIT_ACCOUNT`, the
variable the git-host administrator wires the host to export, and looks the
account up in the config. On a local `file://` push the pushing process's
environment reaches the hook through git → receive-pack, so the export arrives;
`tests/test_receive_hook.py` walks a real bare origin that way.

**Config.** `accounts.conf` is DATA the hook reads; the script names no account
of its own. One `<account>=<capability>` per line, `#` comments and blank lines
ignored; the capability is `agent` (restricted to `kaban/*`) or `merge`
(merge-capable — a maintainer or owner human, or an L2+ agent (07-merging)).
The mapping mirrors the board's permission matrix (07-layout): L2+ agents and
maintainer/owner humans are `merge`, every other account is `agent`. The hook
finds the config beside itself by default, or at the path `KABANAI_ACCOUNTS_CONF`
names.

**Install.** The administrator copies the pair to the git host and installs the
hook at `<bare-repo>/hooks/pre-receive` (executable), with `accounts.conf`
beside it or named by `KABANAI_ACCOUNTS_CONF`, then maps the project's git-host
accounts. A fresh install denies every push until accounts are mapped — the
secure default. This is the receive hook the ACL bullet names as installed at
M4, 10.

## MVP trust model (runner-less, until the wrapper exists)

The agent drives git itself — branch, push, and the merge — from its own
checkout via the terminal, and feeds the ledger by calling `link_branch` /
`report_branch_state` itself. Claude Code does this natively; no wrapper is
required.

One thing is **not** true at M1, and it is worth saying out loud: there is no
merge *grant* to wait for. `request_merge` is installed on the MCP door and
answers `NOT_IMPLEMENTED` until the merge machinery is built (06-tools), so
the sentence "the agent merges after a grant" describes M2, not now. At M1 an
agent with git credentials on its own host can merge a branch the board never
authorized, and the board will hear about it only as a reported `merged`
state. That is the accepted cost of a runner-less start, and the stop is
social rather than mechanical: the review rule (02-reviews), the human
reviewer a risky card requires, and the branch ledger that shows what was
reported when. What M1 does keep is the `done` gate reading the ledger — the
card still cannot be closed without a merged branch row (spikes excepted,
above) — and what M2 adds is the grant, the wrapper-executed push, and the
git-host receive hook that makes `kaban/*` a boundary rather than a
convention (10-M2, 10-M4).

The board gates by **policy + review, not enforcement**. The wrapper model
above is what turns those policies into enforcement.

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
- On the `merged` report: mark `card_branches`, and remove the `blocked_by`
  rows that point at the merged card. At M1 the mark was **all** it did; the
  removal is the M2 machinery KBN-79 landed, owned by the wrapper-executed
  merge above — the merged report removes the dead edges in its own
  transaction, through the cards module's service (`card_links` is the cards
  module's table, and docs/09's split rules send every write to the module
  that owns it), each removal a delete plus the successor's `updated_at` bump
  plus a `card.unlinked` row of the successor it removed. No successor waits
  for that removal, because
  eligibility is derived from the target's stage, not from the row's presence
  (02-rules): the children are pickable the moment the card is `done`. What
  the removal cleans up is dead edges — without it the graph silently fills
  with rows that mean nothing (10-M2).
- A ledger row is not rewritten after the fact. When git disproves a `merged` row
  on a card that is already `done`, the fix is a **new card with its own branch**
  (02-rules): it carries the true report and the correction under review, while
  the old row stays as the record of what was believed and acted on. Repairing
  the old row instead destroys the audit trail this section exists to keep.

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

The host-side half of that contract ships as an artifact (KBN-95):
`deploy/devops-allowlist/` — the agent CLI's permission-allowlist
template (targeted `sudo` entries for specific commands, never
blanket root) and the dedicated-unprivileged-user setup notes. The
board holds none of it: the server never reads or executes the
artifact, and 09-security shapes what opening devops execution means.
The board-side gates the definition of done leans on are built, and
`tests/test_devops_card.py` walks them on a repoless devops card: the
close refuses a success report that does not name every declared
command (`INCOMPLETE_VERIFICATION`, 06-tools), `review_queue` entry
refuses one whose declared commands did not pass as reported
(02-rules), the reviewer re-runs the commands (07-gate), and
`risk=high` refuses an agent reviewer with `ROLE_REQUIRED`
(02-reviews).

One fact the repoless walk faces, named here rather than resolved
(KBN-95): a card with no repo has no branch to merge, and the `done`
gate reads the ledger with the `spike` label as its only exemption
(07-branch-policy) — so a repoless devops card that passes its human
review cannot move to `done`, and its pass filing stops at that gate.
The walk such a card owes ends at the attempt lifecycle +
`review_queue` + the human review. A shaped `done` path for repoless
cards — a domain/label-conditioned exemption, a documented operator
path, or an open question — is left open: KBN-95 recorded the choice
and did not widen the gate.
