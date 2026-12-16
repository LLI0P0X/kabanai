# 02. Card lifecycle

Canonical stage names are lowercase English identifiers — agents and the API
only ever see these. Russian labels exist for the human UI only.

## Stages

| Stage | Human label | Meaning | Default min level to enter |
|---|---|---|---|
| `backlog` | Бэклог | Idea recorded, not yet specified. No acceptance criteria required. | 1 (anyone) |
| `refinement` | Проработка | Decompose to one-session-sized cards, write acceptance criteria and verification, generate translations and `docs_notes`, create branch. | 2 |
| `ready` | Готова к работе | Spec is complete and self-sufficient: an agent starting a fresh session needs nothing except the card. | 1 |
| `in_progress` | В работе | Exactly one live lease held. Attempts are recorded here. | 1 |
| `review_queue` | Ждёт ревью | Worker believes it is done. Verification commands must have passed before entry. | 1 |
| `in_review` | На ревью | A reviewer (agent level ≥2 or human maintainer) is checking against acceptance criteria. | 2 |
| `done` | Готово | Merged. Branch deleted. | 2 to move |

Seven fixed stages. No custom stages in v1 — extension point is documented but
unimplemented.

## State machine

```
                    ┌──────────────────────────────────────────────┐
                    │                                              │ split (refiner
backlog ──► refinement ──► ready ──► in_progress ──► review_queue  │  creates siblings,
   ▲            ▲           ▲  ▲          │    ▲         │         │  parent → done)
   │            │           │  └──────────┘  │    └──────┘         │
   │            │           │   failed attempt: back to ready     │
   │            │           │   with debrief (or escalation,      │
   │            └───────────┴────────────────  see below)          │
   │                spec_unclear failure class                     │
   └───────────────────────────────────────────────────────────────┘

review_queue ──► in_review ──► done
                    │
                    └── review fail ──► ready (review notes attached as comments)
```

`done` has exactly one incoming arrow above. The `parent → done` note belongs to
`split_card`, which M2 built (KBN-75, 06-tools): the split's marking of its parent
is the split's own act — written by the split's transaction, not by `move_stage` —
so the machine's edge set is unchanged, and **no move enters `done` from
`refinement`**: a card that only needs research still walks through
`review_queue` and `in_review` before it closes.

### Rules

- A card may be in **exactly one stage**. `blocked` and `needs_human` are
  flags, never stages — the card stays where it was.
- Blocked is expressed by a `blocked_by` link to another card, not a flag.
  `next_task` and `list_cards(ready)` must exclude any card with an
  unresolved `blocked_by` link (link target not `done`). Blocking is therefore
  **derived from the target's stage, not from the row's existence**: the moment
  the blocker reaches `done`, every card blocked by it is eligible again, with
  the link row untouched. Nothing has to delete an edge to release a successor —
  a rule that made eligibility depend on deletion would park every card sitting
  behind every merged one, and development would stop dead. What a merge may
  clean up is the dead rows themselves, and that is M2 machinery (07-merging).
  A link is a row, so
  it has an un-doing: `unlink_card {card_key, type: blocked_by, to_card_key,
  reason}` deletes it
  (06-tools) and touches no other table. That path is **M1** machinery, not a
  later extra — the `env` failure class writes such a link automatically
  (below), and a link nobody can remove parks a card forever. An agent may
  remove a `blocked_by` link it created; removing one created by anyone else
  is a human act. Two rules keep the graph from rotting: both cards belong to
  one project (cross-project blocking is a 10-candidates item), and a
  `blocked_by` link may not close a cycle over `blocked_by` links.
- Leaving `in_progress` belongs to the live lease. When there is no live
  lease — expired or released — the server falls back to the actor that
  recorded the last attempt: an expired lease would otherwise leave the card
  stuck in the stage it died in, with nobody able to close it. Any other
  actor is refused: `STALE_LEASE` while another lease is live,
  `NOT_LEASE_HOLDER` otherwise.
  "No live lease" covers the window in which the stamp has passed and the sweep has
  not run, so the attempt row is still `leased` (05-leases): the fallback is what a
  dead lease opens, not only what a swept one leaves behind. **And this rule is
  about stage moves.** The attempt verbs next to it are not stage moves and are not
  governed by it — `complete_attempt` and `post_debrief` ask the attempt row's
  `status` and never ask whether the lease is live, which is how the actor that
  lost its lease files the report that routes this card: the routing table below
  working as written, not a second rule beside this one. A hand `release` asks the
  same row and attributes its move to the producer, which is why it clears this
  guard rather than slipping past it (05-leases).
- A reviewer may not be the same actor that produced the attempt.
- Entering `review_queue` requires `complete_attempt` with
  `outcome=success` and recorded verification results where commands exist.
- `done` requires the linked branch to be merged (verified against the ledger
  of reported branch state — agent- or wrapper-reported, 07-git). The one
  exception is a card labeled `spike` (04: research, needs no branch, output
  is a comment or a document): for it the gate reads "no branch row
  recorded", because a rule demanding a merged branch would make a spike
  impossible to close. A `spike` card that *did* register a branch is held to
  the normal rule — the label exempts the branch, not the reporting.
  **The exemption is the branch, never the review.** A `spike` enters
  `review_queue` and `in_review` like every other card and reaches `done` only
  from `in_review` (02-reviews): research nobody read is precisely the output
  this board cannot reconstruct afterwards, so a label that skipped review would
  buy convenience at the cost of the one gate that catches a wrong conclusion.
  At M1 the `merged` row is the agent's own report, and the board believes
  it: what M1 does **not** have is merge *authorization* — `request_merge` is
  declared-not-built until M2 (06-tools), so no gate hands out a merge
  contract. Physically merging is the agent's terminal git (07-mvp), and what
  stops a bad merge at M1 is the review rule above plus a human reviewer, not
  the board. M2 turns that trust into a grant and a wrapper-executed push.
- **`done` is final.** The state machine has no arrow out of `done`, and a
  branch report is not rewritten once the card it justified is closed:
  `report_branch_state` records what its author believed when it spoke, and the
  ledger is a record of statements as well as of git facts. When something later
  disproves a closed card — git contradicts a `merged` row, a reviewer finds the
  conclusion was wrong, the work turns out to be harmful — the correction is a
  **new card with its own branch**, which states what is true now and links to
  the card it corrects (`relates`, 03-ddl); the closed card, its debriefs and
  its ledger rows stay exactly as they were, because rewriting them destroys the
  only evidence of how the board came to be wrong. New card, new branch, new
  review, new `done`. This settled on 2026-10-29 over the KBN-1 case, where a
  `merged` row named a sha that was not an ancestor of the default branch and the
  repair taken was a second report on the same card; that repair predates this
  rule, is annotated in the card's own comment, and is not the pattern to copy.

## Attempt failure and debrief routing

Every attempt ends with a debrief. The `failure_class` (see 04-card-spec)
determines where the card lands and what escalates:

| `failure_class` | Card goes to | Additional effect |
|---|---|---|
| `spec_unclear` | `refinement` | Debrief text is prepended for the refiner |
| `too_hard` | `ready` | Counts against level attempt budget (below) |
| `test_fail` | `ready` | Verification output pointer stored |
| `env` | `ready` | An open card labeled `infra-fix` is reused, else one is created (`guidance.infra_fix_title`, `escalation.infra_fix_min_level`); the original card gets `blocked_by` it |
| `access` | `ready` + `needs_human` | Admin notified in event feed |
| `timeout` | `ready` | Lease expired path, auto-debrief |
| `other` | `ready` | Counts against budget |

## Attempt budget and escalation

- Per (card, level): `escalation.attempt_budget_per_level` failed attempts
  (default **2**) before escalation. What counts is spelled out by the
  predicate in 03-notes (an attempt row whose `status` or `outcome` says it
  did not succeed, plus a failed review of that attempt — no second row). The
  counting window opens at the card's last `card.escalated` event: an
  escalation re-levels the card, so the new level is charged only for what
  happens after it. Nothing else resets the window — a human hand-lowering
  `min_level` least of all (05-escalation) — and no milestone promises a reset.
- Only attempts an **agent** produced count towards escalation. A human's
  failed attempt is recorded like any other — but there is no level ladder to
  escalate a human along, and taking the card again is their own decision, so
  the server raises nothing and sets no `needs_human` on their behalf.
- On budget exhaustion at level L: card's `min_level` is raised to L+1 and an
  escalation event is recorded.
- If `min_level` would exceed the highest agent level, `needs_human` is set
  and the card leaves all agent queues.
- `needs_human` is set explicitly — by any agent, or by a human — and is
  cleared by a human only.
- A card labeled `risky` (migrations, destructive ops, prod deploys) does
  **not** imply `needs_human`, and the two would cancel each other out:
  `needs_human` takes a card out of every agent queue (05-pickup), so a risky
  card that carried it automatically could never be reached by the L3 agent
  the label exists to require. A risky card is guarded by **level and review**
  instead: `min_level 3` to be claimed at all (05-levels), and a human review
  before `done` (02-reviews). Setting `needs_human` on a risky card stays a
  decision someone makes on purpose — an agent that judges the work too
  dangerous to start, or a human keeping agents off it entirely.

## Reviews

- Review is against `acceptance` items, one verdict each: pass/fail with an
  optional note. Overall verdict = all pass.
- A failed review returns the card to `ready` and attaches the per-item notes
  as comments. It also **counts against the attempt budget** of the level of
  whoever produced the reviewed attempt, with class `test_fail` if the cause
  is functional and `other` otherwise: no second attempt row is created —
  the `review.done` event carries `attempt_id`, and the budget query counts
  failed reviews alongside failed attempts (03).
- Reviews by an L2 agent are sufficient for cards with `risk=low|medium` in
  project settings; `risk=high` (e.g. label `risky`) requires a human.
