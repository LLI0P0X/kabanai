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
`split_card`, which is declared-not-built until M2 (06-tools), so at M1 **no move
enters `done` from `refinement`**: a card that only needs research still walks
through `review_queue` and `in_review` before it closes.

### Rules

- A card may be in **exactly one stage**. `blocked` and `needs_human` are
  flags, never stages — the card stays where it was.
- Blocked is expressed by a `blocked_by` link to another card, not a flag.
  `next_task` and `list_cards(ready)` must exclude any card with an
  unresolved `blocked_by` link (link target not `done`). A link is a row, so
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
