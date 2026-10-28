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

Rules:

- A card may be in **exactly one stage**. `blocked` and `needs_human` are
  flags, never stages — the card stays where it was.
- Blocked is expressed by a `blocked_by` link to another card, not a flag.
  `next_task` and `list_cards(ready)` must exclude any card with an
  unresolved `blocked_by` link (link target not `done`).
- Leaving `in_progress` belongs to the live lease. When there is no live
  lease — expired or released — the server falls back to the actor that
  recorded the last attempt: an expired lease would otherwise leave the card
  stuck in the stage it died in, with nobody able to close it. Any other
  actor is refused: `STALE_LEASE` while another lease is live,
  `NOT_LEASE_HOLDER` otherwise.
- A reviewer may not be the same actor that produced the attempt.
- Entering `review_queue` requires `complete_attempt` with
  `outcome=success` and recorded verification results where commands exist.
- `done` requires the linked branch to be merged (verified against the
  ledger of reported branch state (agent- or wrapper-reported, 07-git).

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
  (default **2**) before escalation. Counted from `attempts` rows, reset
  when `min_level` changes.
- Only attempts an **agent** produced count towards escalation. A human's
  failed attempt is recorded like any other — but there is no level ladder to
  escalate a human along, and taking the card again is their own decision, so
  the server raises nothing and sets no `needs_human` on their behalf.
- On budget exhaustion at level L: card's `min_level` is raised to L+1 and an
  escalation event is recorded.
- If `min_level` would exceed the highest agent level, `needs_human` is set
  and the card leaves all agent queues.
- `needs_human` may also be set explicitly by any agent, and is **required**
  for cards labeled `risky` (migrations, destructive ops, prod deploys).
  Humans clear the flag.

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
