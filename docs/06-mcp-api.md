# 06. MCP tool reference

Transport: the board server hosts an MCP HTTP endpoint
(`POST /mcp`, streamable HTTP). Auth: `Authorization: Bearer <api token>`,
mapped to an actor with project scopes (`api_tokens.project_scopes`) — the door's
token verifier calls `authenticate`, the same call every REST route makes, so the
two doors cannot disagree about who a bearer is. The verifier protocol answers only
"usable / not usable", so a bearer the door cannot map is answered `401 invalid_token`
in the SDK's own words; a bearer that maps to an actor but not to the project a tool
acts on opens the door and the tool's own `authenticate` answers `SCOPE_DENIED` in the
body named below — a named contract, not a bare 401.
Level and role checks are server-side per tool call — the agent's claim of
being L2 is never trusted.

Every mutating tool writes an `events` row and bumps `cards.updated_at`.

## Two doors, one service layer

The same app also serves a REST surface — one router per module. **At M0/M1 that
surface is read-only**: a GET per module, authenticated through the same
`authenticate` the MCP door uses, so a web UI can render a board before M3
gives it a login. Writes reach the board through the CLI (a human by hand) and
through MCP tools (an agent by token). A refusal rides HTTP `403` carrying the
error body named below: the status is the transport's choice, the body is the
contract, and both doors render the services' own codes unchanged.

The *presentation* of a bearer is answered in `modules/actors/service.py:present`
— who it authenticates as, which project scopes it reaches, its level and role per
project, and its live leases — so `whoami` over MCP and `GET /whoami` over REST answer
from one place, not from two guesses. `core/tokens.py` keeps only the vocabulary: the
bearer prefix, the scope strings (`project:…`, `jobs:…`), the hashing.

## Tools

| Tool | Min level | Args → effect |
|---|---|---|
| `whoami` | — | → `{id, kind, name, scopes, projects[] {id, role, level, domains}, leases[] {attempt, card_id, lease_expires_at}}` — the one answer `actors.service.present` gives (both doors call it; `level` is null for a human) |
| `next_task` | 1 | `{project, domains?}` → claims and returns the top eligible card (atomic claim + lease creation, 05-pickup). Returns `NO_TASK` otherwise. **M1 amendment:** `project` is required — a pick that named none would guess which of the token's scopes to read, and levels, domains, TTLs and queue order are all per project. `domains` narrows the actor's own domains, never widens them: a request outside them answers `NO_TASK`, not "unrestricted" |
| `claim_task` | 1 | `{card_key}` → lease, or `ALREADY_CLAIMED {assignee, expires_at}` |
| `heartbeat` | — | `{attempt_id?, project?}` → refresh lease: `lease_expires_at = now + TTL`, `heartbeat_at` recorded. Only the actor that produced the attempt refreshes it (`NOT_LEASE_HOLDER`). A dead lease is `STALE_LEASE`, not a renewal. **M1 amendment:** this explicit call is the *only* refresh — docs/05's "automatic on any MCP call" is the runner wrapper's duty and the wrapper lands past M1, so a worker that goes quiet is closed by lease expiry rather than renewed behind its back; `project` is needed when no `attempt_id` is named, because TTL and the stale window are read from it |
| `get_card` | 1 | `{card_key, include_debriefs?: 0..N}` → agent-facing text payload (04-payload). Default N = `limits.debriefs_in_payload`; `0` suppresses the section, a value above N is clamped — the board's own width wins, and nothing is padded to the request. A payload over `limits.card_payload_tokens` answers `BUDGET` with the measured count and the cap, **never** a truncated card: the read is refused as a whole, so a card too wide to read is as visible as a card too wide to write |
| `get_card_raw` | 1 | `{card_key}` → full JSON card incl. links, flags |
| `list_cards` | 1 | `{project, limit, stage?, domain?}` → compact rows (key, title, priority, stage, min_level). Never returns descriptions. `limit` is required so a scan has an end the caller chose; `unblocked_only` is fixed true (02: blocked cards never appear in a live stage) — there is no flag that asks for them, and `limit` cuts the queue's own order, so what a cut keeps is the queue deciding |
| `get_attempts` | 1 | `{card_key, limit?}` → debrief history (for archaeology) |
| `update_card` | refiner fields: 2 | `{card_key, fields}` — L1 may update only `context_pointers`, `labels`. L2 may update spec fields (`title_en`, `description_en`, `acceptance`, `verification`, `docs_notes`, `priority`, `min_level` (up only — lowering requires human), `branch`) |
| `move_stage` | stage-dependent (02 table) | `{card_key, to, reason}` — validated against the state machine; illegal move → error with the legal set |
| `complete_attempt` | 1 | `{attempt_id, outcome, verification_results?: [{cmd, ok, output_ref}], pointers?}` → closes attempt with `status=completed`; `outcome=success` + verification commands present requires all-ok results to enter `review_queue` |
| `post_debrief` | 1 | `{attempt_id, failure_class, summary (within `limits.debrief_summary_tokens`), pointers, suggestion?}` → closes attempt as failure, applies routing (02 table) |
| `add_comment` | 1 | `{card_key, text}` → event `comment.added` |
| `flag_card` | 1 to set, human to clear `needs_human` | `{card_key, set?: {needs_human, risk, suggest_split, blocked_by: card_key}, clear?: [...]}` |
| `create_subtask` | 2 | `{parent_key, title_en, description_en, acceptance?, priority, domain} → new card key` (stage inherited sensibly: from `refinement` parent → `ready`). **Declared, not built:** answers `NOT_IMPLEMENTED` until M2 |
| `split_card` | 2 | `{card_key, children: [...], keep: "none|summary"}` → atomically creates children and marks parent (`done` with `split_from` links, or keeps as summary card). The refinement tool par excellence. **Declared, not built:** answers `NOT_IMPLEMENTED` until M2 |
| `link_branch` | 1 | `{card_key, branch, base}` → registers in `card_branches` (stacked branch when base is another card branch, 07) |
| `record_review` | 2 (human: maintainer+) | `{card_key, attempt_id, items: [{id, pass, note?}], verdict}` → moves card per 02-review rules. **Declared, not built:** answers `NOT_IMPLEMENTED` until M2 |
| `request_merge` | 2 | `{card_key}` → validates review-passed + merge order, returns a merge contract `{base, branch}`; the merge/push is then executed and reported — by the agent itself in the runner-less MVP, by the wrapper once it exists (07-merge). **Declared, not built:** answers `NOT_IMPLEMENTED` until M2 |
| `report_branch_state` | 1 | `{card_key, branch, state: pushed\|merged\|abandoned, head_sha?}` → updates the `card_branches` ledger; in the runner-less MVP the agent posts it itself, later it becomes a wrapper duty |

## Conventions

- **Errors** are structured: `{error: {code, message, legal?}}` with codes
  `NO_TASK, ALREADY_CLAIMED, ILLEGAL_MOVE, LEVEL_REQUIRED, NOT_LEASE_HOLDER,
  STALE_LEASE, UNKNOWN_CARD, BUDGET`, plus the ones the transports need to
  name an id rather than guess: `UNKNOWN_ATTEMPT`, `UNKNOWN_ACTOR`,
  `UNKNOWN_PROJECT`, `UNKNOWN_TOKEN` (bearer the door could not map to an
  actor), `SCOPE_DENIED` (valid token, does not reach that project),
  `ROLE_REQUIRED` (a human role the move needs), `CONFLICT` (the write
  collides with state already recorded — duplicate name, self-referencing
  branch base). `STALE_LEASE` means someone else holds the lease now — the
  agent must stop and re-read the card. `NOT_IMPLEMENTED` — the answer docs/06's
  four declared boundaries give until M2 — is the one code that carries no
  `details` and no `legal`: the answer read no board, so it can name nothing.
- **Idempotency**: `claim_task` and `complete_attempt` are idempotent per
  `(attempt_id)` — safe to retry after network failure.
- **Closing belongs to the producer.** `complete_attempt`, `post_debrief` and
  `heartbeat` act on an attempt the *bearer* produced; naming another actor's
  `attempt_id` answers `NOT_LEASE_HOLDER` — an MCP tool takes no actor argument, so the
  bearer is the only caller there is, and closing someone else's attempt would audit an
  `attempt.completed` no session made. docs/02's reviewer rule mirrored for closing.
  A human re-debriefing an older row by hand is the exception the CLI serves; an agent
  is not.
- **No raw SQL, no direct table access** through MCP. Everything goes
  through tools so invariants (leases, state machine, levels) hold.
- **Declared, not built.** `create_subtask`, `split_card`, `record_review`
  and `request_merge` keep their signatures in the table above — the cards
  and 02/07 prose already reference them — and are installed on the door, so a
  client discovers the boundary instead of guessing that a missing tool is a bug.
  They answer `NOT_IMPLEMENTED` until M2 builds the service behind each, and read
  no board at all: an argument checked there would be a partial rule, and the doc
  promises a boundary is not one. A tool that answers `NOT_IMPLEMENTED` writes
  nothing.
  The level and role gates those four rows declare are *not* enforced at the
  boundary: an L1 agent calling `record_review` gets `NOT_IMPLEMENTED`, not
  `LEVEL_REQUIRED` — a refusal either way, never a silent pass, and docs/05's
  sentence about that call becomes true with the review service in M2.
- **`blocked_by` is a link, not a flag.** `flag_card` with
  `set: {blocked_by: card_key}` writes a `card_links` row of type
  `blocked_by` (02-lifecycle: blocked is expressed by a link). The flags
  `needs_human`, `risk`, `suggest_split` are what `clear` accepts.
- **Agents use plain terminal git, never MCP git tools** (there are none).
  MCP grants merge *authorization* (`request_merge`) and ingests *reported
  state* (`report_branch_state`). Who physically pushes/merges: the agent
  itself in the runner-less MVP (trust model, 07-mvp), the wrapper once it
  exists (enforcement, 07-layout).
- There is no `search_code` tool: agents grep their own worktree. A
  server-side mirror + search is an optional later extra (10-candidates).

## Job-services REST contract (not MCP)

Non-agent workers (translation service today; CI/embeddings later) use a
small REST surface with `jobs:*`-scoped tokens:

```
POST /jobs/translations/claim        → {job:{id, card_id, lang, src_hash,
                                            source:{title, description}}} | NO_JOB
POST /jobs/translations/{id}/result  → {title, description}   # stored into cards.i18n
POST /jobs/translations/{id}/fail    → {error}                # retried until max attempts
```

Claiming uses the same atomic claim/lease/TTL machinery as `claim_task`
(05-leases); jobs are idempotent per `(card_id, lang, src_hash)`.
- The board's REST API (web UI) shares the same service layer as MCP tools;
  MCP is a thin transport, not a second implementation.
