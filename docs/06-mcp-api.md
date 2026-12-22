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

**M3 amendment (KBN-83):** the surface is no longer read-only as a whole — it
carries exactly the five write doors docs/08 names as human actions, each in
the router of the module that owns the verb: `POST /cards/{key}/move`
(`move_stage`, the drag between columns), `POST /cards/{key}/flag`
(`flag_card`) and `POST /cards/{key}/subtasks` (`create_subtask`) in the cards
router, `POST /cards/{key}/claim` (`claim_task`, the human lease) in the
attempts router, and `POST /cards/{key}/branches` (`report_branch_state`, the
mark-merged form of 07-merging) in the gitops router. **M4 amendment
(KBN-87):** the skills library's write doors joined the surface —
`POST /projects/{ref}/skills` (create) and `PUT /projects/{ref}/skills/{name}`
(update) in the skills router, the human-side writer docs/08's Skills editor
calls; the bearer authenticates the same way, scoped by the project, and the
role gate (maintainer/owner) and the versioned write are the service's.
**M4 amendment (KBN-88):** the library's read answers at both doors — the MCP
tool (`get_skills` below) and the REST sibling `GET /projects/{ref}/skills`,
the Skills page's list read, in the skills router: the bearer authenticates the
same way, scoped by the project, the read carries no role gate (registry and
board reads carry none), and both answer from the same `skills.service.read`
call, the sibling responding with the tool's field set
`{name, version, content, sha, project_id}` bare (the registry precedent
`GET /projects/{ref}/agents`' shape), the one field-set builder
(`skills.service.public_fields`, KBN-54's rule) forwarding both — one library
reads identically at both doors. This doc still names no skill write verb: the
writes stay the two human doors above. **M4 amendment
(KBN-91):** the Agents page's human actions joined the surface — three doors
in the actors router, the module owning both tables the acts touch (`agents`,
`api_tokens`): `POST /projects/{ref}/agents/{actor_id}/pause` and
`POST /projects/{ref}/agents/{actor_id}/resume` (docs/08 Agents: "pause
(excluded from `next_task`)"; resume is its inverse — the status returns to
`idle`) and `POST /projects/{ref}/agents/{actor_id}/rotate-token`
(docs/09-security: agent tokens are "rotatable from the UI"). The bearer
authenticates the same way, scoped by the project. Pause and resume gate to a
human holding owner or maintainer — the skills `WRITE_ROLES` precedent for an
act that changes agent behavior — pause refuses an agent holding a live lease
`CONFLICT` naming the card (mid-attempt control is the lease lifecycle, not
pause) and resume refuses a non-paused agent `ILLEGAL_MOVE` naming the status;
the status write composes on `set_status`, so the registered
`agent.status_changed` event rides it. Rotation gates to the owner power
docs/05 names ("token issuance") and, in one transaction, revokes the agent's
live tokens in the project and issues one new one, answering the raw value
once in the established `token issue` shape `{token, id, scopes}`; the old
bearer answers `UNKNOWN_TOKEN` through `authenticate`'s existing mechanism.
This doc still names no MCP verb for these acts: they stay human-side REST
doors only. The paused agent's exclusion from `next_task` is the pickup
algorithm's answer (05-pickup), not a door's. The bearer is the
human's own API token — the UI runs behind token auth without login, a
single-user deployment being a first-class supported mode (08-auth). A door
holds no rule of its own: it authenticates through the same `authenticate`
scoped by the card's project, opens the same `transaction` the MCP handler
opens, calls the same service function with the resolved actor id, and answers
the same success body the tool answers — so one ask means one validation and
one body whichever door carries it, and a refusal rides the same `403` body
unchanged. The rest of the surface stays read-only: `link_branch`, `split_card`,
`update_card`, `record_review` and the rest keep their current doors (CLI and
MCP), and the Job-services routes below stay reserved.

**M5 amendment (KBN-96):** the login door joined the surface — `POST
/auth/login` in the actors router, the module that owns the `humans` table
(08-auth shapes the mechanism): the ask `{name, password}`, correct credentials
set the session cookie, wrong ones refuse `BAD_CREDENTIALS` — the Conventions
entry above — without naming which half failed. The session cookie
authenticates the UI's REST doors alongside the pasted bearer, which keeps
working unchanged: the routes the page calls authenticate through
`actors.service.authenticate_ui` — the cookie first, the bearer after, one rule
for whichever credential the request carries — and the `Authorization` header
is optional there, because the cookie can carry the auth alone. A cookie's
reach is the memberships its actor holds (05): one naming a non-member of the
project the route acts on presents nobody for that project and falls through
to the bearer, exactly as a cookie that does not verify does — `SCOPE_DENIED`
stays the bearer path's own answer to a credential that does not reach the
project. The MCP door stays bearer-only: the cookie never authenticates a
board tool call, and the verifier is unchanged. The Job-services routes below
stay `jobs:*`-token-only — their contract is token-scoped. The routes the page
does not call (`/whoami`,
the projects reads, `/cards/{key}/comments`, `/attempts/{ref}`, the
branch-ledger read) stay bearer-only; a UI card that grows a fetch onto one
extends the set. The sentence above — the UI runs behind token auth without
login — is the single-user state the cookie joins: a deployment with no
password set runs exactly as it did, and single-user mode stays first-class
(08-auth).

The *presentation* of a bearer is answered in `modules/actors/service.py:present`
— who it authenticates as, which project scopes it reaches, its level and role per
project, and its live leases — so `whoami` over MCP and `GET /whoami` over REST answer
from one place, not from two guesses. `core/tokens.py` keeps only the vocabulary: the
bearer prefix, the scope strings (`project:…`, `jobs:…`), the hashing.

## Tools

| Tool | Min level | Args → effect |
|---|---|---|
| `whoami` | — | → `{id, kind, name, scopes, projects[] {id, role, level, domains}, leases[] {attempt, card_id, lease_expires_at}}` — the one answer `actors.service.present` gives (both doors call it; `level` is null for a human). The same read answers at the human-side door when a bearer is typed: `kabanai token whoami --token <bearer>` goes through `actors.service.present` itself and answers the body `whoami` answers, forwarded untouched — both doors answer from the same service call, and neither transport builds its own view of the actor, so the terminal answer and the door answer can be compared verbatim for one bearer. The CLI has no header to carry the bearer, so it is typed, which makes it visible in the local process list — a fact about the transport, not a new secret-handling concept. A bearer `authenticate` cannot use — unknown, revoked or expired — is refused `UNKNOWN_TOKEN` at the terminal as well, with its `details`, never an empty body or a partial identity |
| `next_task` | 1 | `{project, domains?}` → claims and returns the top eligible card (atomic claim + lease creation, 05-pickup). Returns `NO_TASK` otherwise. **M1 amendment:** `project` is required — a pick that named none would guess which of the token's scopes to read, and levels, domains, TTLs and queue order are all per project. `domains` narrows the actor's own domains, never widens them: a request outside them answers `NO_TASK`, not "unrestricted". **This verb scans, so a damaged column refuses it:** the pick reads the `flags` of the `ready` cards through `cards.service.pickable`, so one `ready` card of the named project whose `flags` text does not parse into the JSON docs/03 declares for it is answered `MALFORMED_COLUMN` — `details.malformed` naming every damaged row the pick read, `details.count` its number (06-conventions, KBN-50) — and never `NO_TASK`, which would be a claim of an empty queue the board could not read, and never the pick a scan of the readable rows alone would hand back. No other stage and no other column is consulted here, so damaged text anywhere else does not shut a pick |
| `claim_task` | 1 | `{card_key}` → lease, or `ALREADY_CLAIMED {assignee, expires_at}`. `assignee` is the holder's **name**, not its id: an agent reads a name, and no MCP tool takes an actor id, so an id in that body would be a fact the caller cannot act on. A card an open `blocked_by` link holds out of the queue is refused the same way it is named: `ILLEGAL_MOVE` whose message and `details.blocked_by` carry every blocker **by card key**, never the card ids a `card_links` row stores (03-ddl) — the next move the caller can take is to finish *that* card, and it takes it by key (the `unlink_card` precedent below). *When* a link blocks is 02-rules' rule; this row types only what the refusal carries. A caller already at its `max_concurrent_attempts` is refused here with `BUDGET` — it named a card (05-pickup). **This claim consults `flags`, so a damaged column refuses a *fresh* claim — and the lease answers come first (06-conventions, KBN-61):** the live-lease guard runs ahead of the consult, so damaged text changes nothing about the two lease answers this row already types: the actor that already holds the live lease on that card gets **that lease** back — the idempotent re-claim the **Idempotency** convention below promises, same row, no second insert, no second `attempt.started` — even when the stored `flags` text will not parse, and a second caller still gets `ALREADY_CLAIMED` naming the live lease. **Those two lease answers are about a live lease, and the guard reads only one** (03-notes): on a card whose lease died and has not yet been swept (05-leases) there is no lease for this row to name, so the claim falls through to the stage guard and answers `ILLEGAL_MOVE` — *only a `ready` card may be claimed; `<key>` is in `in_progress`* — and **not** `ALREADY_CLAIMED`, whose `details` would name a holder and an expiry the caller could wait on when the lease is already gone. The card is not free and this row does not free it: it stays with its producer until a close, a hand `release` or the sweep (05-leases, 02-rules). What a damaged column refuses is the claim that would *open* a lease: the `needs_human` guard reads the named card's `flags` after those lease answers, after the stage and blocker refusals, and before the claim writes anything — a **single-card consult**, the shape KBN-49 settled for `flag_card` and the `done` gate — so a card holding text that does not parse into the JSON docs/03 declares for it answers `MALFORMED_COLUMN` naming the card and the column (06-conventions, KBN-58), at both doors (`kabanai attempt claim` answers the same body at the terminal) and to whoever named it: the consult runs before the claim learns whether the caller is human (level `None`) or agent, so a human claim is refused with exactly the body an agent's is. Nothing of a refused claim lands — no attempt row, no lease, no `card.moved` row, no `attempt.started` row, and `cards.updated_at` does not move |
| `heartbeat` | — | `{attempt_id?, project?}` → refresh lease: `lease_expires_at = now + TTL`, `heartbeat_at` recorded. Only the actor that produced the attempt refreshes it (`NOT_LEASE_HOLDER`). A dead lease is `STALE_LEASE`, not a renewal. **That refusal is the whole of what a dead lease costs the producer at this verb** (05-leases, 06-conventions): the row is still `leased` until the sweep flips it, so the attempt stays its producer's to close, and the bearer check runs ahead of the expiry check — a caller that is not the producer is answered `NOT_LEASE_HOLDER` and never reaches `STALE_LEASE`. **M1 amendment:** this explicit call is the *only* refresh — docs/05's "automatic on any MCP call" is the runner wrapper's duty and the wrapper lands past M1, so a worker that goes quiet is closed by lease expiry rather than renewed behind its back; `project` is needed when no `attempt_id` is named, because TTL and the stale window are read from it |
| `get_card` | 1 | `{card_key, include_debriefs?: 0..N}` → agent-facing text payload (04-payload). Default N = `limits.debriefs_in_payload`; `0` suppresses the section, a value above N is clamped — the board's own width wins, and nothing is padded to the request. A payload over `limits.card_payload_tokens` answers `BUDGET` with the measured count and the cap, **never** a truncated card: the read is refused as a whole, so a card too wide to read is as visible as a card too wide to write. The same read answers at the human-side door when it is asked: `kabanai card show <key> --payload` goes through `cards.service.payload` itself and answers the body `get_card` answers (`{key, payload}`), so the two doors can be compared verbatim for one card; it asks at the door's default `limits.debriefs_in_payload` window and names no wider one, and the same `BUDGET` refusal with the same numbers applies there — the terminal is never handed a shortened card either. Asked without `--payload`, `kabanai card show <key>` keeps the compact projection (`key, stage, priority, min_level, domain, title, labels, flags, branch`): `card list` and the queue depend on cheap rows, so prose crosses the terminal only when the caller types the ask. Either ask parses the columns it renders — the payload view reads `context_pointers`, `acceptance` and `verification`, the compact projection reads `labels` and `flags` — and a stored column of this card that does not parse into the shape docs/03 declares for it answers `MALFORMED_COLUMN` naming the card and the column at either door, **never** a payload with that section left out and never a traceback (06-conventions). A key no card answers is `UNKNOWN_CARD` naming the key at either door |
| `get_card_raw` | 1 | `{card_key}` → full JSON card incl. links, flags. The JSON columns are parsed back on the way out, so a stored column that does not parse into the shape docs/03 declares answers `MALFORMED_COLUMN` naming the card and the column (06-conventions) rather than a body that hands back the broken text in a list's place or drops the field |
| `list_cards` | 1 | `{project, limit, stage?, domain?, label?, flag?}` → compact rows (key, title, priority, stage, min_level). Never returns descriptions. `limit` is required so a scan has an end the caller chose; `unblocked_only` is fixed true (02: blocked cards never appear in a live stage) — there is no flag that asks for them, and `limit` cuts the queue's own order, so what a cut keeps is the queue deciding. **Filters narrow the queue, they never replace it:** `stage`, `domain`, `label` and `flag` all apply to what the queue decides, the `blocked_by` exclusion stays unconditional, and `limit` cuts what survives all of them. `flag` resolves against the closed flag set of the `flag_card` row (`needs_human`, `risk`, `suggest_split`) — `blocked_by` is not filterable because it is a link, not a flag (*`blocked_by` is a link, not a flag* below), and the exclusion this row already fixed is what that fact decides here. A `flag` outside the set is refused `UNKNOWN_FLAG`; a defined flag no card of the project carries answers the empty list, which is a true fact about the board. `label` resolves against the labels the project's cards actually carry — M1 keeps no label registry, so "known to this build" can only mean "some card here carries it" — and it resolves **before** the other filters apply: a `label` no card in the project carries is refused `UNKNOWN_LABEL`, while a label some card carries but this stage or domain none of answers the empty list. Both refusals name the rejected value in `details` and carry the list the caller can choose from (06-conventions), and never answer an empty list: an empty list is a claim about the board, and a typo'd filter would make that claim false. `kabanai card list` carries the same two filters as `--label` and `--flag`, one value each, not repeatable; both doors answer from the same service call — neither transport builds its own rows. **`project` is required at both doors, and the terminal is not the exception:** `kabanai card list` names the project too, so an ask that types no `--project` is answered by argparse usage text on stderr and exit 2 — the same answer `kabanai card next` already gives — never by a code of this table, and no door answers rows of a project its caller did not name. This read has no unscoped form at M1: a listing is **one project's listing**, so the compact row keeps exactly the five fields above and names no project (03: `key = prefix || '-' || number`, so a row's key already carries its project), and the label vocabulary the `UNKNOWN_LABEL` refusal offers — `legal` and `details.known` — belongs to the named project alone: it never carries a label another project's cards hold. `UNKNOWN_FLAG` is not scoped that way, because the flag set this row names above is closed and global. A real cross-project listing is a different feature and this row does not have it: it would owe the caller's project memberships, a row field naming which project each row belongs to, and a `project` that stops being required — so there is no `--all-projects` hatch at the terminal and no service call that answers every project at once. **A filter that reads a JSON column turns this read into a scan, and a scan carries that rule (06-conventions, KBN-50):** `label` consults the stored `labels` once per row — once for the project vocabulary the `UNKNOWN_LABEL` refusal is built from, once again in the filter itself — and `flag` consults the stored `flags` once per row, so one row that scan reaches, holding text that will not parse, refuses the **whole** listing `MALFORMED_COLUMN` (and for `label` the vocabulary read reaches every row of the named project, stage or domain filter or no filter at all, so damaged `labels` cannot hide behind a `--stage` cut), with `details.malformed` naming every damaged row the scan read, sorted by card key then column, and `details.count` its number. No partial listing, and no empty list standing in for rows the board could not read. The order inside that scan is decided rather than left to the code: the closed-set `flag` check answers first, before any column is read; damaged `labels` outrank `UNKNOWN_LABEL`, whose `known` list is built out of exactly the unreadable rows; damage outranks the `limit` cut. And a listing that types **neither** filter consults no JSON column at all, because the compact row parses none, so it still answers over a project whose rows hold damaged text — the refusal is the cost of the filter, not of the listing |
| `get_attempts` | 1 | `{card_key, limit?}` → debrief history (for archaeology), newest first: one entry per attempt naming the attempt, its actor, its `status`, its `outcome` and its `failure_class`, and `kabanai attempt history --card <key>` is the same history at the human-side door. **One caller-facing item, one field set, answered the same at every door that answers the history** (KBN-54, 2026-12-13): the entry names the debrief `summary` at every door — the terminal's projection carried no `summary` until that day — and the REST sibling `GET /cards/{key}/attempts` answers the same item instead of the whole row (06-conventions names the route a sibling door of this read, KBN-60). The field set is named once, in this row: `attempt`, `actor`, `status`, `outcome`, `failure_class`, `summary`, `verification_results`, `pointers`, `usage`; docs/04 names no field set for `attempt history` and grows no second copy of it. Since 2026-11-01 (KBN-52) every entry at **both** doors answers **`verification_results`** too — the verification report that attempt stored, keyed by exactly the name docs/03 gives the column, because a client holding only verbs has no other way to ask the question the trust mechanism rests on: did this attempt run the commands this card declares, and what did each one say? Every door that answers the history runs the stored text through `attempts.service.reported_items`, so one attempt cannot mean two things depending on which door read it: **the parse is shared and so is the projection** — the one caller-facing item is built in `attempts.service.history_items`, the place every transport calls, and no transport builds its own view (the `get_comments` pattern). What this row used to carry — "**the parse is shared, the projections are not**, and each door's own field set stays as it is today" — is the sentence the KBN-54 ruling amended on 2026-12-13: the history answers one field set, not one per door. The same two entries gained two more keys on 2026-11-02 (KBN-63), at **both** doors: **`pointers`** and **`usage`**, spelled exactly as docs/03 spells those columns and holding the object the attempt reported there — the branch, the commits, the transcript file, and what the run cost. The reason is the KBN-52 reason repeated: a client holding only verbs has no other way to ask where an attempt's work lives or what it cost, and a card's payload view shows a transcript *path* inside rendered prose without ever handing over the object it was read out of. What that read does is **copy**, and the copy rule is named here because it is the half a reader cannot infer from a field that arrived filled in. An item answers the keys it was stored with, so an item stored with no `output_ref` reads back carrying **no such key** — never `""`, never `null`: an empty `output_ref` would claim the command produced no output, while the stored row says nobody recorded one, and the second is the fact. A stored `ok: false` stays `false` even on an attempt whose `outcome` is `success`, and that attempt keeps the `outcome` it closed with — the read re-judges nothing, and a report that contradicts a verdict is the evidence a reviewer needs to see, not something to smooth over. Nothing is sorted, de-duplicated or re-run: stored order, and a command reported twice answers twice. An attempt that reported nothing answers the `[]` this column declares as its default, which is a true fact about a live attempt rather than a stub. The two blobs obey the same copy rule, and their default is the `{}` docs/03 declares for each column: an attempt that reported neither reads back `{}` at both doors — **never** `""`, never `null` — and an object that named two of the keys docs/04 shows reads back naming exactly those two, in stored order, with nothing invented to complete docs/04's example. Their parse is the shared guarded one too, `attempts.service.reported_object` sitting beside `reported_items`, so neither transport holds a parse of its own. What an item must contain, and what refuses a bad one, stays docs/03's and `complete_attempt`'s (06-conventions): an item stored before that guard existed reads back exactly as it stands, and no verb of this build repairs one. **Over stored text that will not parse, this history is a scan** (06-conventions, KBN-60), and on 2026-11-02 (KBN-63) its radius widened to **three** attempt columns per row — `verification_results`, `pointers` and `usage` — because a read that hands a caller a blob has to be able to read it: one attempt row whose `verification_results`, `pointers` or `usage` cannot be read refuses the **whole** history at both doors with `MALFORMED_COLUMN` — no partial rows come back beside a list of the ones left out, and no `limit` hides the damage, because the guard consults every attempt row of the named card **before** any cut, so `kabanai attempt history --card <key> --limit 1` answers over a damaged board the same refusal an uncut read answers. A damaged `pointers` refuses this history as plainly as a damaged report does, and that matters because the same column is read somewhere else with no guard in front of it: `cards.service._debrief_line` pulls `pointers.transcript` to render a card payload's `Previous attempts` section (04), and that render is **not** this scan — damaged bytes in that column therefore reach a card read that has no designed answer for them, which 06-conventions records as an open question rather than settles by changing a payload line this card does not own. Because the damaged row is an attempt and not the card the caller named, each `malformed` pair there names three things: the `card`, the `column` and the **`attempt`** (06-conventions). The `review_queue` entry gate keeps reading the column itself (02-rules), and since 2026-11-02 (KBN-60) it reads it through that same guard, as a **single-attempt consult**: a `move_stage` into `review_queue` whose card's latest attempt holds text that will not parse answers `MALFORMED_COLUMN` with `details` carrying `card`, `column` and `attempt` — **never** `ILLEGAL_MOVE`, whose `declared`/`not_ok` pair would be built out of the report the board could not read — and the refused move writes nothing: the card keeps the stage it stood in and no `card.moved` row appears in the feed. Neither door repairs what it refused to read: no verb of this build re-types one attempt's stored blob, since `complete_attempt` writes all three of these columns at the close and `post_debrief` writes `pointers`, and nothing amends a closed attempt's row (06-tools) |
| `update_card` | refiner fields: 2 | `{card_key, fields}` — L1 may update only `context_pointers`, `labels`. L2 may update spec fields (`title_en`, `description_en`, `acceptance`, `verification`, `docs_notes`, `priority`, `min_level` (up only — lowering requires human), `branch`). An update that names **no field** is refused `MALFORMED_ARGUMENT` with the editable set in `legal` (06-conventions): an edit that named nothing changed nothing, and the only alternative answer is a `card.updated` row listing no fields plus an `updated_at` bump — an audit row claiming a change that did not happen. The same edit answers at the human-side door: `kabanai card update <key> --actor <name>`, whose flags map onto the fields this row names one for one (`09-server-internals` states that mapping, because the CLI grammar has no table anywhere in these docs), each repeatable flag keeping the shape the same flag has on `kabanai card add`. The verb builds that field dict and calls `cards.service.update` — the one function every edit in this row goes through, and the same call this door makes — so it carries no level check of its own: one guard below both doors is the whole point of the sibling. Both answer `{key, stage, fields}`, so the two answers can be compared verbatim for one edit, and a refusal reaches either door with the same code and the same `details`. A terminal list flag **replaces** the column it names, exactly as this row's field does: naming two `--label` flags sets the card's labels to exactly those two. Both doors carry the four list columns (`acceptance`, `verification`, `context_pointers`, `labels`) as JSON **text** — that is the shape docs/03 stores, `kabanai card add` writes and `get_card_raw` parses back into a list — so this row's `fields` value for a list edit is itself JSON text (`{"labels": "[]"}`), and a terminal flag builds the same text. What that text must parse to is not open: docs/03 types each of the four columns — `labels` an array of strings, the other three an array of objects carrying the keys docs/04 renders (`id`/`text`, `cmd`, `path`) — and a `fields` value that is a real list instead of text, or text that parses into anything else, is refused `MALFORMED_ARGUMENT` with `details.field`, `details.expected` and `details.received` (06-conventions), with no column, no event and no `updated_at` bump written. The shape is read in `cards.service.update`, so both doors refuse alike and neither transport holds a check of its own; the terminal's list flags build well-formed text, which is why they answer this refusal only for a value that is typed wrong in shape, not in spelling. **The create path reads the same shape with the same function** (06-conventions): `kabanai card add` hands `cards.service.create` its four list columns, that call renders them into the same JSON text the column holds, and the same `require_list_shape` reads that text **before the card number is minted** — so a badly shaped create ask answers this row's code with this row's `details`, and nothing is written at all: no card row, no `card.created` event and no card number consumed, which is what the key of the next accepted create shows. Creation had no MCP tool at M1 (`create_subtask` was the declared boundary of this table); M2 built it (KBN-74), so the door's `create_subtask` is a second create path and both doors hand `cards.service.create` the same four list columns — a create ask answers this row's code whichever door carries it. The terminal remains the human-side create door, and its answer changes where it is the service that refuses: `card add --acceptance lonely-id` builds an item with an `id` and nothing else, and that stores today, while the spec has the service below the `id|text|verify` parser refuse it — the parser itself is left exactly as it is. The terminal cannot type a list that is given but empty, so clearing `labels`, `context_pointers`, `acceptance` or `verification` to `[]` stays this door's alone — an asymmetry the board records rather than invents a `--clear` to close |
| `move_stage` | stage-dependent (02 table) | `{card_key, to, reason}` — validated against the state machine; illegal move → error with the legal set. Entering `in_progress` belongs to the mover's own live lease (02-rules), and a card an open `blocked_by` link holds back is refused there with exactly the refusal `claim_task` types above: `ILLEGAL_MOVE`, every blocker named **by card key** in the message and in `details.blocked_by` — the ids the link rows hold stay internal, because a caller of this door has no use for them. **Leaving `in_progress` is the other half of that rule, and it names the lease it asks about:** with no live lease — a died-and-unswept lease included, the row still `leased` (05-leases) — the card belongs to the actor of the **last recorded attempt**, whose own move this guard passes, while a different caller is answered `NOT_LEASE_HOLDER` naming that actor, and *not* `STALE_LEASE`, which this row answers only while a live lease stands in someone else's name (02-rules). Inside that window it is the destination gate that stops the producer, never the ownership guard: `review_queue` still asks for the closed `outcome=success`, `in_review` still refuses its own producer, and `in_progress` stays shut to every caller until a live lease exists again. `reason` is prose the caller states, so it is capped by `limits.reason_chars` (`BUDGET` with the measured length and the cap, never a shortened reason kept on the row). Entering `done` is guarded by the ledger gate, and that gate opens the card's `labels` only when the ledger hands it nothing merged to read (06-conventions, KBN-49): with a merged report on the branch the card points at, the `spike` question is never asked, and a `labels` column nobody can parse stands in nobody's way. With no merged branch to read, the `spike` exemption needs that column, and text that does not parse answers `MALFORMED_COLUMN` naming the card and the column — **never** `ILLEGAL_MOVE`, whose legal set would point the caller at stages that do not answer, and never a private reading of unreadable labels as *not a spike*. Nothing of the refused move lands: the card keeps the stage it was in, and no `card.moved` row is written |
| `complete_attempt` | 1 | `{attempt_id, outcome, verification_results?: [{cmd, ok, output_ref}], pointers?, usage?}` → closes attempt with `status=completed`; `outcome=success` + verification commands present requires all-ok results to enter `review_queue`. An `outcome=success` report that never **names** a command this card's `verification` column declares is refused `INCOMPLETE_VERIFICATION` **before the attempt row closes**: the message names the uncovered commands, `details` carry `missing` and `declared` — the same pair the `review_queue` door names on entry (02-rules) — and the attempt stays **live**, so the actor runs what it skipped and completes *the same attempt* instead of costing the card a second one. Nothing amends the report of a completed attempt afterwards — that row is the record idempotency keys on — which is exactly why the refusal belongs at the close and not later. Only `success` is asked: a `failure` or `partial` report closes without covering the declared set, because the honest way out of trouble is a closed attempt plus a debrief (02-routing), and a command **reported failing** is a command named, so it closes; the all-ok demand stays where it was, the `review_queue` door, which remains the backstop for a report that was true at close and went stale. The declared set is read off the card row, never from a setting: no command string lives in config. **What each item of the report says is checked by the service**, so both doors refuse alike: `cmd` and `output_ref` must be non-empty strings and `ok` a real boolean, and an item that is not that — no `ok` at all, an `output_ref` that is the empty string, an `ok` holding the `"true"` no door produces — is refused `MALFORMED_ARGUMENT` **before the attempt row closes and before any part of the report is stored**, with `details` carrying `index` (which item), `item` (that item as sent) and `field` (which part of it fails). The refusal reads the report and no board state, so it names nothing about the card and the same ask answers with the same body at either door. Shape is asked for every outcome, because docs/03 types the column whatever the verdict is; that is a different question from the coverage above, and a command nobody declared is a stored fact rather than a refusal — under-coverage already has `INCOMPLETE_VERIFICATION`, over-coverage has none, and neither job moves into the other. **The two pointer columns are guarded at this same layer, at both doors, on 2026-11-02 (KBN-63).** `pointers` and `usage` are objects spelled as docs/03 spells those columns (`{branch, commits, transcript, files, stash}` and `{input_tokens, output_tokens, cost_usd, seconds}`; 04 shows one of each filled in), and both doors take both: the terminal has `--pointers-json` and `--usage-json`, and the door now takes `usage` as well as `pointers` — before this it took only `pointers`, so a usage report filed through the door was **dropped without a word** while the same value typed at the terminal reached the column, and closing that gap is what adds `usage?` to this row (docs/03 and 04 already named the column and its shape; this row was the half that lagged). One column, one rule, the same stored bytes whichever door filed it. What the service asks of each is the **outer kind only**: the value must be an object, and anything else is refused `MALFORMED_ARGUMENT` **before the attempt row closes and before any part of the report is stored**, with `details` naming the `column` and the `found` kind. The door asks the outer kind and **no more**: the inner keys those docs sketch are not a grammar this build enforces — asked by KBN-64 on 2026-11-04, which settled the **read** half (the bound at the head of 06-conventions) and left this question standing in item 6 of 10-open — so `{}` and `{"branch": "b"}` both land, and a `commits` holding a number is not this build's refusal. Where that service-level guard bites is named rather than implied: **at neither door does a non-object reach it today**, because both transports type the argument before the service sees it (the transport case of `MALFORMED_ARGUMENT`, 06-conventions) — the terminal answers its own usage text and exit 2, the door answers its schema validation with error text and no structured body — and the case exists because `attempts.service.complete` is the one write path both doors share, so a caller that reaches it with no transport in front of it meets the guard there and cannot store a non-object in either column. Bytes stored before a guard existed are answered **read**-side, by the `get_attempts` scan and the gate consult (06-conventions). Both columns are **capped**: the cap is the existing `limits.card_payload_tokens`, and each column is a subject of it named exactly `attempt.pointers` and `attempt.usage` (09-server-internals names that cap's subjects), measured on the JSON text the column would hold — the same form the sibling subject `attempt.verification_results` is measured on — so an over-cap report answers `BUDGET` carrying `subject`, `unit`, `cap` and `measured` at either door, with **nothing stored**: no column of that report written, the attempt still `leased` with its lease still live, and the same `attempt_id` closes afterwards with a report that fits. Nothing is ever truncated, and a report refused for its width is not being refused for its kind. The CLI's own refusal of a typed entry stays exactly as `MALFORMED_ARGUMENT`'s transport case describes (06-conventions), and the service never re-cuts what a door already cut: separators past the third field belong to the third field, while an entry that escaped a separator earlier and still carries a surplus one is refused at the terminal and never reaches this service (06-conventions, KBN-40). **The close asks the row, not the lease (05-leases, 06-conventions):** `lease_expires_at` is read nowhere on this path, so a report filed after its lease died and before housekeeping swept it closes with the `outcome`, the verification report and the pointers its producer filed — and `ILLEGAL_MOVE` here names only a row already closed as something else. The sweep neither answers this call nor repeats it: `dead_leases` reads rows whose `status` is still `leased`, so a completed attempt is never swept and never counted twice |
| `post_debrief` | 1 | `{attempt_id, failure_class, summary (within `limits.debrief_summary_tokens`), pointers, suggestion?}` → closes attempt as failure, applies routing (02 table). **The `pointers` this report writes is guarded and capped by the two rules the close already applies to that column (2026-11-02, KBN-65).** The argument is an object spelled as docs/03 spells `attempts.pointers`, and what is asked is its **outer kind** and no more: an *array*, a *string*, a *number* or a *boolean* answers `MALFORMED_ARGUMENT` with `details` naming the `column` and the `found` kind, the same body the close answers for the same value because it is **one guard, not two** (06-conventions names the passage's `found` vocabulary and the two absences it does not refuse: an argument never handed, which keeps the column's `{}` default, and a JSON `null`, which no door lets through to the guard) — `attempts.service._require_object` is the function both verbs call, and a second kind test for one column, or a second name for its cap subject, is how two writes of one column drift apart. Its **width** is the same existing cap under the same subject name, `attempt.pointers` (09-server-internals names that cap's subjects), measured on the JSON text the column would hold and refused `BUDGET` carrying `subject`, `unit`, `cap` and `measured`. Neither rule truncates, and both run **before anything of the routing**: a report refused for its pointers writes no attempt close, no `attempt.debriefed` row in the feed, no stage move, no `infra-fix` card, no `blocked_by` link, no `needs_human` flag and no `min_level` bump — which is the sentence below already writing, for the same reason (report and routing are one transaction) — and the attempt stays `leased` with its lease live, so the same `attempt_id` files the debrief again with a `pointers` that fits and the routing lands. Only the outer kind is asked: the inner keys stay the question KBN-64 asked on 2026-11-04 and left standing in item 6 of 10-open, and the render of this column in a card payload stays the open question 06-conventions records. **What this card does not reconcile:** the argument is required at the door and optional at the terminal — `kabanai attempt debrief <id> --class <class>` run without `--pointers-json` writes nothing to the column, which on a fresh attempt is docs/03's `{}` — so the **requiredness** of this one argument diverges between the doors. That divergence is recorded as the state of the two grammars, not fixed here: a card about a column's width and kind does not decide a door-parity question, which belongs to the KBN-54 family. **An `env` escalation can be refused by a card column the routing has to read (06-conventions, KBN-59):** the reuse half of the 02 `env` row — an open card labeled `infra-fix` is reused, else one is created — is a **scan**: one consult of the stored `labels` per row of this project's cards, so one row that read reaches, holding text that will not parse into the JSON docs/03 declares for `labels`, refuses the **whole** `post_debrief` `MALFORMED_COLUMN` — at either door, since `kabanai attempt debrief <id> --class env` runs this same service call — with the scan's `details` shape (`malformed` the `{card, column}` pairs sorted by key then column, `count` their number). Those pairs name every damaged row **the lookup reached**, never every card of the project: the lookup answers as soon as it finds an open `infra-fix` card, so a lookup that found one refuses nothing, and one that found none names only what it actually read. **Nothing of a refused escalation survives** — the report and its routing are one transaction, so the refusal writes no attempt close, no `attempt.debriefed` row in the feed, no stage move, no `infra-fix` card and no `blocked_by` link; the alternative, the debrief landing in a second transaction while the lookup cannot, was weighed and is **not built**, because it would leave a card routed with its escalation unwritten and reopen the one-transaction rule (09-server-internals). **What stays is what makes the refusal bearable:** the attempt is still `leased` and its lease is still live, so the same `attempt_id` with the same `failure_class` and `summary` is filed again once the column reads — a refused escalation costs the actor no attempt, and the report that it was stuck is not erased by the refusal. **Who fixes what:** whoever holds one of the named cards re-types the column the refusal named — `labels` is editable through `update_card` / `card update` for a caller whose level may edit it, exactly as 06-conventions already allows for an editable column, while `flags` has no door-side repair at this milestone (KBN-49) — and this verb has no repair step of its own, because no ask of this build re-types a column from inside the ask the damage refused. **The debrief asks that same row, and never the lease (05-leases, 06-conventions):** filed in the window where the lease died and the sweep has not run, it closes its own attempt with the `failure_class` its author saw and routes the card by that class, the move attributed to the producer (02-rules) — the answer this board most needs from a worker whose lease died, and the reason no `STALE_LEASE` stands at this verb. |
| `add_comment` | 1 | `{card_key, text}` → event `comment.added` |
| `get_comments` | 1 | `{card_key, limit?}` → this card's comments, newest first: each entry naming the actor (`actor_id`), the comment `text` and the moment it was written (`created_at`). A comment is an event row (03-notes: `comment.added`, payload `{text}`), and this read projects those rows into a field set a caller can act on — the actor who wrote it, what it says, and when. The terminal sibling is `kabanai card comments <key> [--limit N]` and the REST sibling is `GET /cards/{key}/comments`; both answer from the same service call (`cards.service.comments`), and neither transport builds its own view. `limit` is optional and cuts the newest-first list; the guard runs over every comment row **before** the cut, so a small `limit` hides no damage (06-conventions, the scan order). Scoped by the card's project like every other card read. **Over stored text that will not parse, this read is a scan** (06-conventions): one `comment.added` row whose `payload` column does not hold the JSON docs/03 declares for it refuses the **whole** read `MALFORMED_COLUMN` with the scan's `details` shape (`malformed` the `{card, column}` pairs sorted by card key then column, `count` their number), never a shortened list and never a traceback. No verb of this build re-types an event row's payload — events are append-only — so the repair is repository-side, by whoever holds the file. A key no card answers is `UNKNOWN_CARD` naming the key at either door |
| `flag_card` | 1 to set, human to clear `needs_human` | `{card_key, set?: {needs_human, risk, suggest_split, blocked_by: card_key}, clear?: [needs_human\|risk\|suggest_split]}` — `clear` takes flags only; a `blocked_by` written through `set` is removed by `unlink_card`, because a flag and a link are different rows. The ask reads the `flags` column it is about to rewrite, and a column holding text that does not parse into the JSON docs/03 declares for it answers `MALFORMED_COLUMN` naming the card and the column (06-conventions, KBN-49): the flag is not written, no `card.flagged` row is published and `cards.updated_at` does not move. And an ask naming no key at all — `set` and `clear` both empty — is refused `MALFORMED_ARGUMENT` (06-conventions, KBN-71) for the reason this table's `update_card` row gives an edit naming no field: the ask asked for a flag change and named nothing to change, and the alternative answer is the `flags` text written back as it stands plus a `card.flagged` row listing no flags and a `cards.updated_at` bump — an audit row claiming a change that did not happen. When one card could trigger both refusals, the empty ask answers first: it reads no board state — the argument is refused where it is read, the reason 06-conventions gives the transport case — so the damaged column is never consulted for an ask that named nothing, and a named ask on the same column keeps the `MALFORMED_COLUMN` answer this row states first. `blocked_by` is a key the ask can name, so an ask carrying it alone is a link write and not an empty ask; the refusal's `details` carry the ask as received, `set` and `clear`, and its `legal` the keys the caller can choose from. Both guards sit in `cards.service.flag`, so no transport holds a check of its own and nothing of a refused ask lands: no column write, no `card.flagged` row, no `updated_at` bump — and the ask has exactly two write doors at M1 — this tool and the terminal sibling `kabanai card flag <key> --actor <name>` (04-flags names its grammar: repeatable `--set NAME=VALUE` / `--clear NAME`, one flag per entry, spelling converted — `true`/`false` become booleans and nothing else) — and three since KBN-83: the human REST door `POST /cards/{key}/flag` (docs/08 names flag/unflag `needs_human` as a card action), calling this same service function and answering the same `{key, flags}` body. The terminal holds no rule of its own — it builds the ask's argument and calls this one service function — so both doors answer `{key, flags}` on success and the same body on refusal: the human-only clearing of `needs_human`, an ask naming no key, an unknown key, a non-boolean value, a bad `risk`, a damaged column alike. `09-server-internals` maps the terminal's edit flags one for one, and a flag is not a field, so the flag verb maps onto no field there. The one-write-door sentence this row used to carry — that the CLI grammar names no flag sibling — stopped being true when KBN-55 gave the terminal its sibling, and the property it claimed for a door grown later, an automatic answerer of the same body, is spent on the door a human actually types at. The two-write-doors sentence this row used to carry — "and at M1 this ask has exactly two write doors: this tool and the terminal sibling …, the REST surface staying read-only" — stopped being true the same way, when KBN-83 gave the REST surface the door docs/08 had named as a card action all along: the count above is the fact it is spent on |
| `unlink_card` | 1 (a link the bearer itself created); human for any | `{card_key, type: blocked_by, to_card_key, reason}` → deletes that `card_links` row and writes `card.unlinked`. Ships at **M1**: the `env` failure class creates an `infra-fix` card and links it without asking anyone, so the undo has to exist in the same milestone or one bad link strands a card forever. What it refuses: a pair from two projects (`CONFLICT` — the one-project rule of 02-rules, re-read here rather than re-written); a `type` this build cannot unlink (`ILLEGAL_MOVE` with the legal set, which at M1 is `blocked_by` alone — the rest arrive with the splitting machinery); a link this card does not record (`ILLEGAL_MOVE`, and the refusal names the links it **does** record, since a wrong `to_card_key` is a caller mistake the caller can fix); a link the bearer did not write (`LEVEL_REQUIRED`, naming its writer); an over-long `reason` (`BUDGET`, 06-conventions). No cycle guard runs on an undo: deleting a row cannot close a cycle, and the graph rules are enforced where a link is written (below, *`blocked_by` is a link, not a flag*) |
| `create_subtask` | 2 | `{parent_key, title_en, description_en, acceptance?, priority, domain} → new card key and its inherited stage`. The child is minted in the parent's project by `cards.service.create_subtask`, the orchestration over `create` — the one writer of a card row — carrying a `parent` link from the child to the parent, in the caller's one transaction with the `card.created` and `card.linked` rows and the `updated_at` bumps (09-server-internals). **The caps apply to the child exactly as they apply to any create**: `limits.title_chars` on the title, `limits.description_words` on the description, `limits.card_payload_tokens` measured on the card as it would read, and `acceptance` through the same `require_list_shape` the `update_card` row reads **before the mint** (KBN-48) — a child too wide to read answers `BUDGET` naming the subject and consumes no card number, a badly shaped list answers `MALFORMED_ARGUMENT`, and neither writes a row. **The level gate is the board's own**: an agent below `stage.refinement` is refused `LEVEL_REQUIRED` by the service, never silently passed and never by the door; a human carries no level and this row names no role. **Stage inheritance**: from a `refinement` parent → `ready`, the case this row has always named; from a parent in any other stage → `refinement`, a rule KBN-74 recorded where the row stated one example and no more — mirroring the parent is not available past `refinement` (`in_progress` needs a live lease, `review_queue` a closed success attempt, `in_review` and `done` the review and ledger gates a just-minted row cannot pass), and `refinement` is the stage 02 names for decomposing and shaping, so a child born of a parent the board has not shaped or has already moved past lands where its own shaping pass happens. **Two readings this row records rather than assumes**: the `parent` link is not a blocking source — blocking stays derived from open `blocked_by` rows alone (02-rules), so the child is pickable and claimable like any card — and the child starts with clean `labels`, because inheriting the parent's would hand it rules nobody asked for it (`risky`'s human review, `spike`'s branch exemption). No terminal sibling exists: the row has never named a `kabanai` verb, and the terminal's create door stays `card add`, which calls the same `cards.service.create` |
| `split_card` | 2 | `{card_key, children: [{title_en, description_en, acceptance, verification, priority, domain, docs_notes?, context_pointers?}], keep: "none\|summary"}` → the refinement tool par excellence: every child is minted in the parent's project by `cards.service.split`, the orchestration over `create` — the one writer of a card row — each carrying its own `acceptance` items and `verification` commands (what makes it one-session-sized, and what the `review_queue` gate reads from the child, 02-rules), with a `split_from` link from each child to the parent, all in the caller's one transaction with the `card.created` and `card.linked` rows and the `updated_at` bumps (09-server-internals). **The caps apply per child exactly as they apply to any create** — `limits.title_chars`, `limits.description_words`, `limits.card_payload_tokens` measured on the card as it would read, the same `require_list_shape` before the mint (KBN-48) — and a child over any cap refuses the **whole** split: the transaction is one transaction, so a refused child costs the parent nothing and consumes no card number; creating the children that fit and refusing the rest would leave a parent split in half by a cap nobody chose (the reading KBN-75 records). **The parent is marked per `keep`**: `none` marks it `done` — docs/02's `parent → done` note, the split's own act and not a `move_stage` edge, so the `done` ledger gate does not judge it, and the parent's own attempt and ledger rows stay exactly as they were (07: a ledger row is not rewritten after the fact); `summary` keeps it in the stage it was in and rewrites its `description_en` to name the siblings by key — a pointer set, 04 — measured as any description write is (09-config), the `split_from` links carrying what it became. **The stage and actor rules this row fills** (the M1 row stated the effect and named neither — KBN-75, legitimacy 1): a split is allowed from `refinement` — the stage 02 names for decomposing — and from `in_progress`, where a worker discovers the card is too coarse; any other stage answers `ILLEGAL_MOVE` naming the legal pair; an agent below `stage.refinement` is refused `LEVEL_REQUIRED` by the service — splitting is refinement work, as `create_subtask`'s gate is — a human carries no level, and from `in_progress` the 02 ownership guard bites as it does for every move out of that stage: the live lease holder, or the last attempt's actor when no lease is live (`STALE_LEASE` / `NOT_LEASE_HOLDER`). **Child stages** follow the `create_subtask` inheritance the row records: a `refinement` parent shapes a `ready` child, an `in_progress` parent a `refinement` one. **The child shape is typed here** — the hole the M1 row left (`children: [...]` untyped) filled, KBN-75: the six named fields are required per child, `docs_notes` and `context_pointers` optional; `labels` and `min_level` are not carried, the child starting with clean `labels` (KBN-74's reading) and the default level, which escalation raises. An empty `children` list answers `MALFORMED_ARGUMENT`: a split creates the siblings it names. No terminal sibling exists: the row has never named a `kabanai` verb |
| `link_branch` | 1 | `{card_key, branch, base}` → registers in `card_branches` (stacked branch when base is another card branch, 07). The **first** link for a card also writes the primary-branch pointer — the `BRANCH:` line of the payload render (04) — and that write joins the capped write set: it is measured the way `update_card` measures, the card as it would read afterwards, against `limits.card_payload_tokens`. A first link that would cross the cap answers `BUDGET` naming the measured count and the cap, at either door, and writes nothing: the ledger row and the pointer are one transaction, or neither (09-enforcement, write side). Nothing is truncated and no branch name is clamped; since the first link wins, a stacked link onto a card that already carries a pointer changes no rendered line and measures nothing. The route back is prose: a shrinking `card update` always lands |
| `record_review` | 2 (human: maintainer+) | `{card_key, attempt_id, items: [{id, pass, note?}], verdict}` → records the reviewer's verdicts on the named attempt and moves the card per the 02-review rules, in `reviews.service.record`'s one transaction. The tool **executes nothing**: the re-run of the card's `verification` commands (07-gate) is the reviewer's own terminal act — the commands are on the card exactly so reviewers never improvise — and this row takes the verdicts the reviewer judged. The ask is read before the board: `verdict` is `pass` or `fail` (a third word answers `ILLEGAL_MOVE` with the legal set) and must agree with the items, 02-reviews giving the overall verdict as all pass — a verdict the items contradict answers `MALFORMED_ARGUMENT` naming the failing ids; an empty `items` list names no verdict and is refused the way the empty flag ask is (06-conventions, KBN-71); an item outside `{id: non-empty string, pass: boolean, note?: non-empty string}` is refused naming its index and field. Then the reviewer gates: the attempt must belong to the card (`CONFLICT`; an id the board never made is `UNKNOWN_ATTEMPT`, a key it never made `UNKNOWN_CARD`), the reviewer may not be the producer of the reviewed attempt (`ILLEGAL_MOVE`, the 02-rules reviewer rule read here rather than only at the door that admitted them), an agent below `stage.in_review` is `LEVEL_REQUIRED`, a human without the maintainer or owner role is refused as `move_stage`'s `in_review` gate refuses one, and `risk=high` requires a human (`ROLE_REQUIRED`, 02-reviews). **Fail:** the card returns to `ready`, every item note lands as a comment of its own — capped as `card.comment` is, against `limits.card_payload_tokens`, so a long verdict splits into comments and is never cut (09-config) — and the review charges the attempt budget of the level of whoever produced the reviewed attempt with **no second attempt row**: the `review.done` event carries `attempt_id`, the counting query already counts it (03-notes), and exhaustion raises `min_level` in the same transaction per 02-attempt-budget. **All pass:** the card moves on the 02 diagram's only arrow out — `in_review → done` — through `cards.service.move`, so the ledger gate still applies: a pass filed before the merged report answers that gate's `ILLEGAL_MOVE` and writes nothing. The review holds no stage rule of its own; the board's guards answer instead, and every refusal rolls the review back with it — the one transaction holds the event, the comments and the move together. The move a fail review names (`ready`) is legal from `in_review`, `refinement` and `in_progress`; `in_progress` is shut to a reviewer by the ownership rule — only the lease holder or the last attempt's actor moves the card out, and that actor is the producer, whom the reviewer rule above already refuses — so a fail filing lands from `in_review` or from a card parked in `refinement`, where it routes exactly as one anywhere else: that corner is a recorded decision (KBN-73 review), the 02-review rules naming no stage and a guard invented for one being a rule the docs do not state. The other stages refuse by the move's legality — `review_queue` names `in_review` alone, `done` has no way out, `backlog` names `refinement`, a card already in `ready` moves nowhere — and the pass side is the ledger gate's: `done` is legal from `in_review` alone. The rules live in the `reviews` module, which owns the event (03-notes: a review is a `review.done` event row; v1 keeps no table for them), and no terminal sibling exists: the row has never named a `kabanai` verb, and a human reviewer presents the project's own token at this door |
| `request_merge` | 2 | `{card_key}` → the merge grant (07-merging): validates review-passed and merge order, returns the contract `{base, branch}` the executor performs the sequence on. The rules live in `gitops.service.grant` — a read that writes no row and publishes no event, the docs naming no grant event (KBN-79) — and the handler holds no check of its own. **Review passed** is a `review.done` event with verdict `pass` on the card: the grant *reads* the review service's event the way the budget query reads it and re-judges nothing (the review rule is another card's), so a card with no review, or with a failed one, answers `ILLEGAL_MOVE` naming the card and the stage — the precondition pattern the `review_queue` and `done` gates answer with. **Merge-capable** is 07-merging's: an agent below the level docs/05's table bundles with `record_review` (`stage.in_review` — no settings key names a merge level, and the review gate already reads that key for the bundle; KBN-79's recorded reading) is `LEVEL_REQUIRED` naming required and actual; `risk=high` asked of an agent is `ROLE_REQUIRED` (the human-only rule, the `record_review` gate's shape); a human without the maintainer/owner role is `ROLE_REQUIRED` (06-conventions: a human role the move needs). **Stacked-graph order** reads the board's own blocking answer — an open `blocked_by` link whose target is not `done` refuses `ILLEGAL_MOVE` naming every such target by key, the claim gate's shape — because 02-rules derives blocking from the target's stage, and a ledger-only reading ("the parent has a merged row") would misfire on the cards 02 exempts: a done spike parent never carries one. The contract: `base` is the project's merge target (`git.default_branch` — 09's table names it "merge target / base"; at grant time the stack has resolved, the parents merged and their branches deleted after the merge push, so the target is the default — the ledger row's recorded `base` is what the branch was cut from, not the contract's), and `branch` is the card's primary branch (`cards.branch`, the first link, what the `done` gate reads); a card carrying no branch answers `CONFLICT` naming that `link_branch` records one first, the `report_branch_state` row's shape for a branch the card never linked. The wrapper executes the contract at M2 (KBN-79: fetch → no-ff merge → push the base → delete the branch → report merged + head sha, 07-merging — no squash, the attempt-attributed commits are the audit trail); at M1 the merge is the agent's own terminal git under the MVP trust model (07-mvp), and this grant is the authorization the board owes before that merge. **The level gate is the board's own**: an L1 agent calling it is refused `LEVEL_REQUIRED`, pinned in tests/test_request_merge.py |
| `report_branch_state` | 1 | `{card_key, branch, state: pushed\|merged\|abandoned, head_sha?}` → updates the `card_branches` ledger; in the runner-less MVP the agent posts it itself, later it becomes a wrapper duty. A branch the card never linked is refused `CONFLICT` naming that `link_branch` records it first — a state report never touches the card's primary-branch pointer and writes no rendered line, so it measures no payload: the `merged` report the `done` gate reads for the pointer's branch still lands on a card whose payload view answers `BUDGET`. A report on a card already `done` is refused `ILLEGAL_MOVE` — `done` is final (02-rules): the card is closed and its ledger rows are frozen, a branch report is not rewritten once the card it justified is closed, and the correction is a new card with its own branch carrying the true report while the old row stays as the record of what was believed (07-merging; KBN-79 pinned it in tests/test_request_merge.py). The `merged` report also does the ledger work 07-merging names: it removes the `blocked_by` rows that point at the merged card — dead edges, in the report's own transaction, through the module that owns `card_links` |
| `get_branch` | 1 | `{card_key}` → the whole `card_branches` ledger of one card: `{branches[] {branch, base, state, head_sha, reported_at}}`, in branch-name order — a card carrying stacked branches (07) answers every row, none cut. A card that never linked a branch answers the empty list: that is a true fact about that card. A key no card answers is refused `UNKNOWN_CARD` with the key in `details`, never an empty answer — the empty list already says "no branches", so it cannot also say "no such card". This is the read that shows a client what the `done` gate will judge (02-rules): the same rows the gate reads, through the same service call, no second query path. The state on a row is what `report_branch_state` was told, never a probe (07): the server still runs no git |
| `get_skills` | 1 | `{project}` → the project's skills-library rows — workspace-shared (`project_id` null) and the project's own — as `{skills[] {name, version, content, sha, project_id}}`, the body the wrapper's sync duty consumes (05-runner duty 2, KBN-78): the duty orders them, the project's own winning a name collision (last-wins), and the row's `sha` (sha256 of the content) is what it compares by. A project the board does not know is refused `UNKNOWN_PROJECT` naming it, never an empty library for a typo. The library is **written at the human REST doors only** (08 Skills, KBN-87: `POST /projects/{ref}/skills` creates at version 1, `PUT /projects/{ref}/skills/{name}` updates incrementing `version`, both gated to maintainer/owner) — this table names no skill write verb: an agent reads the library, a maintainer or owner edits it |

The terminal carries a feed read of its own — `kabanai events show [--project <name>] [--card <key>] [--limit N] [--after <id>]` — which runs `events/bus.py:feed` and answers event rows oldest first by `events.id`, each naming its `id`, `type`, `project_id`, `card_id`, `attempt_id`, `actor_id`, `payload` (the parsed JSON) and `created_at`. The cursor `--after` pages forward from a given event id and `--limit` cuts the window. This is a **generic feed**, not a comments projection: one `limit` interleaves every event type, so a caller who wants one card's comments reads them through `get_comments` above, which filters to `comment.added` rows and projects each into `{actor_id, text, created_at}` newest first. The feed read is scoped by project when `--project` is named and by card when `--card` is named.

## Conventions

- **Errors** are structured: `{error: {code, message, details?, legal?}}`,
  where `details` carries what the caller can act on (`ALREADY_CLAIMED` names
  the live lease, `BUDGET` names the measured count and the cap). Every prose
  value a caller states has its cap in `limits` — including the `reason` a
  `move_stage` or an `unlink_card` carries (`limits.reason_chars`, deliberately
  generous: the cap is there to stop a runaway dump reaching the feed, not to
  shorten a real explanation). Codes:
  `NO_TASK, ALREADY_CLAIMED, ILLEGAL_MOVE, LEVEL_REQUIRED, NOT_LEASE_HOLDER,
  STALE_LEASE, UNKNOWN_CARD, BUDGET`, plus the ones the transports need to
  name an id rather than guess: `UNKNOWN_ATTEMPT`, `UNKNOWN_JOB` (a job id the
  queue never made — the jobs routes' sibling of `UNKNOWN_ATTEMPT`, KBN-93),
  `UNKNOWN_ACTOR`, `UNKNOWN_PROJECT`, `UNKNOWN_TOKEN` (bearer the door could
  not map to an actor), `BAD_CREDENTIALS` (the login door's refusal — the
  name and password presented match no stored login in `humans.auth_hash`;
  which half failed is never named, KBN-96), `SCOPE_DENIED` (valid token, does not reach that project),
  `ROLE_REQUIRED` (a human role the move needs), `CONFLICT` (the write
  collides with state already recorded — duplicate name, self-referencing
  branch base, a link that would duplicate or strand), `MALFORMED_ARGUMENT` (a
  value the caller typed does not fit the grammar that argument is declared
  with), `MALFORMED_COLUMN` (a stored column does not hold the JSON shape
  docs/03 declares for it — text that will not parse, or text that parses into
  the wrong kind — the paragraph below, which also states whose columns the set
  reaches and what a refusal must name for each),
  `INCOMPLETE_VERIFICATION` (an
  `outcome=success` report that leaves a command this card declares out of it —
  the paragraph below), `BUSY` (the store
  would not hand over its write lock within `database.busy_timeout_ms`, so the
  service read no board state at all and can name nothing about the card: the
  caller's move is to run the same call again, not to edit anything — the
  `details` carry the timeout that expired, which is the only fact there is),
  and `NOT_A_BOARD` (the file the board path names is not a board — no file
  there, bytes that are not a SQLite database, or a SQLite file carrying no
  `alembic_version` table — so the service read no board state at all and can
  name nothing about any card: the caller's move is to name the board it meant
  with `KABANAI_DB` or `--db`, or build the named file with the migration,
  never to read an empty store as `UNKNOWN_CARD` or `UNKNOWN_PROJECT`; the
  `details` carry the `path` that was tried).
  `BUSY` and `NOT_A_BOARD` are refusals of the *store*, not of the board, and
  they still get named codes rather than driver tracebacks, because the
  deployment store is PostgreSQL (09-server-internals) and a lock failure
  there is the same contract behind a different driver; `NOT_A_BOARD` names
  the *file* the board path resolved to (09-server-internals), not anything in
  it, and is answered before an empty store can be handed to a caller.
  `MALFORMED_ARGUMENT` refuses neither the board nor the
  store but the *argument*: the value does not fit the grammar that argument is
  declared with, and no reading of it may be stored as if it did. It answers
  wherever an argument cannot be carried by the grammar it is declared with, and
  which layer reads that grammar is a fact about the argument, not about the
  code: today one case is parsed by a transport and four are read by a service;
  the count is of the cases numbered below, so an ask that joins a case's rule
  on a sibling argument — the flag side of the first case, KBN-71 — is read by
  the service without numbering a case of its own.
  The transport case is a delimited argument — the CLI's
  `cmd|ok|output_ref` of a reported verification result, the shape docs/03
  `attempts.verification_results` keeps. A report with fewer fields than that order has no verdict slot at
  all, and a verdict slot holding a word that is neither an accepted verdict nor
  its negative reports nothing, so guessing `ok: false` there would record a
  failed verdict nobody reported, and the `review_queue` gate reads exactly that
  field. That answer read no board state, so it names nothing about the card;
  what the caller can act on is in `details`, which carry the rejected entry and
  the expected order, while `legal` carries the verdict words the slot accepts.
  That transport case is one entry of one verb, and the grammar it reads is now
  written for **all four** of the terminal's delimited orders — named here on
  2026-11-04 (KBN-40), before the parser enforced it, because these docs had
  never stated how a delimited entry is cut at all (09-server-internals says the
  CLI grammar has no table of its own, and 03-notes now holds the rule):
  `id|text|verify` for `card add --acceptance` and its `card update` sibling,
  `cmd|note` for `--verification`, `path|note` for `--pointer`, and
  `cmd|ok|output_ref` for `attempt complete --verification`. The boundaries are
  the separators that are **not** escaped — `\|` a literal separator, `\\` a
  literal backslash, any other backslash verbatim — and the first
  `len(fields) - 1` of them cut the fields, so the remainder belongs to the last
  field and a verify command carrying a quoted alternation stays one field
  (03-notes). Escapes resolve in the fields before the last one and the last
  field keeps the bytes it was typed with, which is what keeps a stored
  `grep -nE "x\|y" f` the command its author typed. The second half of that case
  is a refusal this passage owed: an entry that escapes a separator in a field
  **before the last one** has declared that it knows this grammar, and for such
  an entry the declared order is exact. More unescaped separators than
  `len(fields) - 1` is a mis-typed entry, and guessing which of them the author
  meant for the last field would store a row whose boundary is this transport's
  invention — so it answers `MALFORMED_ARGUMENT`, the code this convention
  already carries, and **nothing of the entry is stored**. Its `details` carry
  `entry` (the entry exactly as typed), `expected` (the field order) and
  `position` (the offset into the entry where the first surplus separator sits,
  the one character the caller has to change), and `legal` carries the two
  escape spellings. An entry that declares no escape is cut as it has always
  been — the last field still takes every separator after the last boundary —
  and that is what keeps every entry this board stores correctly today legal. An
  entry that does declare an escape in a non-final field is stored damaged by the
  old cut, so the refusal costs it nothing it had. What the rule cannot do is
  reach backwards:
  a row written before it keeps its bytes, and no verb of this build rewrites
  one (06-tools, `update_card`).
  The service case is an `update_card`, or its terminal sibling `card update`,
  whose `fields` names no field at all (06-tools): the call asked for an edit
  and named nothing to edit, so the service refuses it instead of answering
  success. Unlike the transport case, this one holds the card, so the refusal
  *can* carry something the caller acts on: `legal` is the editable set that
  row allows. An ask of the same shape on the flag side joins the rule, named
  here on 2026-12-12 (KBN-71): `flag_card`, or its terminal sibling
  `kabanai card flag`, whose `set` and `clear` name no key at all — the call
  asked for a flag change and named nothing to change. Answering it with
  success would write the `flags` text back as it stands and publish a
  `card.flagged` row listing no flags beside a `cards.updated_at` bump, the
  same false audit row this case refuses for the edit beside it (06-tools
  `flag_card`). The refusal carries what the caller acts on: `details` the
  rejected value — the ask as received, `set` and `clear` normalized to what
  the call reads, so an omitted argument and an empty one answer one body at
  the two doors — and `legal` the keys the caller can choose from, the ask's
  vocabulary. The guard sits in `cards.service.flag`, the one writer of the
  column, beside KBN-49's parse guard: one guard below both doors, and nothing
  of the refused ask lands — no column, no event, no bump.
  The other service case reads the grammar of a value rather than
  the set of fields: a `fields` entry for one of the four list columns
  (06-tools `update_card`) is carried as JSON **text**, and docs/03 types what
  that text must parse to — `labels` an array of strings, `acceptance`,
  `verification` and `context_pointers` an array of objects each carrying the
  keys docs/04's payload render reads (`id` and `text`, `cmd`, `path`; the
  optional tail stays optional, exactly as `card add` leaves it). A real list
  where text belongs, text that is not JSON, and JSON that parses into another
  shape are refused alike, and **before anything of the edit is written**. Both
  other answers store a row the board cannot read back: the driver would be
  handed a value it cannot bind, or the column would hold text the next read
  cannot parse — and that render indexes those very keys while measuring
  `limits.card_payload_tokens`, so an item missing one crashes the reading of a
  card this door had just accepted. And a required value that is the empty
  string is refused too (docs/03, KBN-51): the keys a read needs to name an
  item — `id` and `text` for `acceptance`, `cmd` for `verification`, `path` for
  `context_pointers` — are required to hold a non-empty string, because an
  empty one makes the item impossible to name in the `review_queue` gate's
  reported map. Optional values (`verify`, `note`) stay allowed to be absent
  or empty. Its `details` carry `field` (which column
  was sent), `expected` (the shape docs/03 gives it) and `received` (what the
  caller sent); for the empty-value case they also carry `index` (the item's
  position) and `key` (which required key is empty), so the caller knows which
  flag to retype; `legal` stays out, since the field is named right and only
  its value is wrong. The service reads this grammar and no transport does, because
  both doors hand the same dict to `cards.service.update` — one guard below both
  doors, the rule that same row already states for the level checks. Answering
  the empty edit with success would write a `card.updated`
  event listing no fields and bump `cards.updated_at` beside it, and the feed is
  the record of what changed — a row for a change that did not happen makes it
  say something false. **The create side of that second case is the same guard,
  not another one**, named here on 2026-11-01 (KBN-48): `kabanai card add` →
  `cards.service.create` renders its four list columns into the JSON text those
  columns hold and reads each one through the same `require_list_shape`, so a
  create ask and an edit ask carrying the same badly shaped list answer with the
  **same body** — same code, same `details.field`, `details.expected` and
  `details.received`, no new code name and no new setting. Two facts that follow
  are stated here rather than left for a reader to infer. The create read runs
  **before the key is minted**, so a refused create consumes nothing: no row, no
  `card.created` event, and no card number — the next accepted create gets the
  number this one did not earn. The `limits.card_payload_tokens` check stays where
  it is, after the mint, because the payload it renders contains the key the mint
  produced, and there the one-transaction rollback is what keeps the sequence
  whole (09-server-internals: one transaction per mutation). And
  `details.received` on a create refusal is the JSON text that column would have
  held, which is the text the edit path is handed: that is what makes the two
  answers comparable, and what a test compares rather than a wording copied out
  of here. The third service case, named
  here on 2026-11-01 (KBN-38), is an **item** of a `complete_attempt` report:
  docs/03 types every entry of `attempts.verification_results` as
  `{cmd, ok, output_ref}`, and the `review_queue` entry gate asks each declared
  command for an ok verdict in that very field (02-rules), so an item that
  cannot say how a command went is not evidence and must not be stored.
  `attempts.service.complete` reads that shape for **every** outcome: `cmd` and
  `output_ref` must be non-empty strings and `ok` a real boolean, and anything
  else refuses. A string sitting in the `ok` slot refuses too, because the CLI
  turns the verdict words above into a boolean before it ever calls the service,
  so a `"true"` reaching it is a type no door of this board produces. Unlike the
  transport case this one is handed a dict, not a typed entry, so the service
  splits nothing: `cmd|ok|output_ref` is the terminal's grammar, separators past
  the third field belong to the third field, and re-cutting what a door already
  cut correctly would make the service's answer depend on which door answered.
  Its `details` carry `index` (which item), `item` (that item exactly as sent)
  and `field` (which part of it fails), and `legal` stays out: the closed set of
  verdict words belongs to the terminal's grammar, and at this layer the caller's
  fix is a boolean, not a word.
  The fourth service case, named here on 2026-11-02 (KBN-63), is a **whole value**
  rather than an item of one: the `pointers` or the `usage` an
  `complete_attempt` hands the service, both of which docs/03 types as an
  **object** — and the `pointers` a `post_debrief` hands it, which is the **same
  column** and therefore the same ask, joined the same day (KBN-65). An argument
  whose outer kind is not an object does not fit the grammar that argument is
  declared with, and no reading of it may be stored as if it did. Its `details`
  carry `column` (which column of the ones this case covers the caller sent) and
  `found` (what kind arrived, in words, from the one vocabulary the read guard
  shares: *an array*, *a number*, *a boolean*, *a string*). An argument that was
  **never handed** is not one of those kinds: the guard asks only what arrived, so
  an omitted pointer set keeps the `{}` docs/03 declares as that column's default,
  and this case has no refusal for an absence — it would name nothing for the
  caller to correct. A JSON `null` is a value, not an absence, and **no door of
  this build hands one to this ask**: the terminal's `--*-json` parser answers
  usage text and exit 2, the door's argument model answers its own prose with no
  structured body (both pinned as the transport case). *null* remains a word
  `kind_word` prints, and the read side really does meet it in stored bytes; what
  the write case refuses is a wrong shape, never a missing one. **Only the outer
  kind is asked**, and the limit is written
  here because it is the whole shape of the guard: the inner keys docs/03 and
  04 sketch for those columns are not a grammar this build enforces, at this door
  or at a read: KBN-64 asked it on 2026-11-04, settled the **read** half (the bound
  at the head of 06-conventions) and left the rest standing, which item 6 of
  10-open now keeps — so `{}` and `{"branch": "b"}` land exactly as
  sent, and a `commits` holding a number is not this build's refusal. This case
  sits **beside** the item case above rather than inside it: an item of a report
  is refused for its keys, a pointer object for its kind, and neither job moves
  into the other. It answers below both doors like every service case here, and
  the check belongs in the service even though **no door of this build can
  produce the ask today** — each transport types these arguments before the
  service sees them, which is the transport case's job and not this one's, and
  the case is open at this layer because `attempts.service.complete` and
  `attempts.service.post_debrief` are the write paths both doors share for these
  columns, and they hold this guard as **one function**
  (`attempts.service._require_object`) rather than as a sentence apiece. What the
  first version of this passage claimed — that `complete` was the only path
  anything below the doors reached those columns by — was a contradiction the
  KBN-65 card fixed rather than a rule it changed: the `get_attempts` row says
  plainly that `post_debrief` writes `pointers`, so a guard that lived only in the
  close left one write of that column unguarded. A refusal here stores nothing,
  exactly as the next paragraph says of all of them; for a debrief that promise is
  the routing-wide one its tool row names, because report and routing are one
  transaction.
  In none of these cases does the refusal store anything: the
  argument is refused where it is read, and the transaction that verb opened
  commits no row, so no card column, no attempt, no event and no `updated_at`
  bump carries it.
  `MALFORMED_COLUMN` names the
  stored side of the same fact: a column of a row does not hold the JSON shape
  docs/03 declares for it — **text that will not parse, or text that parses into
  the wrong kind**. One fact and one code: docs/03 declares a `cards.flags`
  object and a `cards.labels` array of strings, so a column holding another kind
  is as unreadable to the asks below as text that will not parse, and that second
  half joined this set on 2026-11-02 (KBN-56) instead of becoming a second code.
  The kind that half asks about is a column's **outer** kind, and the bound is
  written here in the same breath as the trigger, because a reach this long
  invites a caller to ask the set about the contents of a column and the docs had
  never bounded it. What docs/03 declares for a column is the whole of the
  declaration: `labels` keeps `array of strings`, so a string is inside that
  column's shape and `an array holding a number` is refused; `cards.flags` keeps
  `object`, and the keys its DDL comment goes on to sketch
  (`{"needs_human":bool,"risk":"low|medium|high","suggest_split":bool}`) are a
  second thing — the same DDL types that column TEXT with a default of `{}` and
  names no key grammar, and a comment is not DDL. So a stored `flags` of
  `{"needs_human": "yes"}` sits on the near side of the set: the column holds the
  object docs/03 gives it, and every ask that consults that column reads the value
  **as it stands** — the claim's `needs_human` guard, `flag_card` rewriting the
  map, a listing filtered by `flag` — and none of them refuses it by name. Which
  keys a `flags` object may hold and what kind each value may be is a
  **write-side** fact: `cards.service.flag` is the only ask that writes the
  column, and it refuses an unknown key, a `risk` outside the three levels, and a
  `needs_human` or `suggest_split` that is not a boolean, each as `ILLEGAL_MOVE`.
  A second authority over that grammar at **read** time was weighed on 2026-11-04
  (KBN-64) and is **not built**, on two grounds: the write validates that
  vocabulary once already, so a shape table over the flag keys would be a second
  authority over one vocabulary; and it would make `flags` the only column whose
  **inner** shape is checked at read, while the three attempt columns a read hands
  over — `verification_results`, `pointers`, `usage` — are declared nowhere in
  `COLUMN_SHAPES` and are read on the parse half alone, which is how one table
  stops meaning one thing. And the row that would put a wrong flag *value kind* in
  front of a read guard is a row no verb of this build can write, so the answer to
  a hand-edited database is 09's `tools/` reader — the repository-side half of
  that tree, whose only entry today is the `doc_drift` checker — and not a
  per-column grammar inside a read guard. What survived that ruling is a question,
  and item 6 of 10-open keeps it open: whether docs/03 should ever declare that
  sketch as a shape, and what a repository-side inspection owes a stored row no
  verb could have produced. Neither half is built here.
  Where a tool row of this section says "text that does not parse" it names this
  set, whose reach now includes kind; the rows keep their shorthand, because this
  paragraph is the one place the set is described. Which columns carry a declared
  kind is the narrow half this settles: the two card columns read through the one
  parse below have theirs declared once, beside that parse, so no service,
  transport or repo holds a kind test of its own. Of the four *list* columns, the
  three the payload renders already refused this code when an object was stored
  where an array belongs (KBN-46's read guard, untouched here), and all four stay
  refused at the write by `MALFORMED_ARGUMENT` (KBN-46 again, also untouched);
  `labels` is the one of the four this parse reads, so it gains the kind docs/03
  already declares for it and nothing else. And no `attempts` column joins that
  declaration, which is why a wrong-kind `verification_results` is recorded open
  below rather than answered here. Every ask this
  section named until 2026-11-02 read a column of a **card** row, and the
  widening below says which asks read a column of an **attempt** row instead —
  a widening of the set, not a new code and not a rewrite of the card-column
  asks, whose answers and `details` stay exactly as they were. Which kind of
  ask was reading it is no part of that fact, and the board settled that on
  2026-11-01 (KBN-49): an ask that **consults** a column before deciding — a
  mutation — answers this code with the same `details` a read answers, because
  the ask class changes nothing about the row the board could not read. The
  service case above
  is what keeps such text from arriving — before it, a door would accept a
  `fields` value that was not the shape it carried, and the row it wrote then
  failed on the next read. Such a read refuses the ask as a whole: no answer
  hands back the broken text where a list belongs, no answer leaves the column
  out, and no answer is a traceback. Dropping it is the worse of the two
  failures: `VERIFICATION` is the section docs/04 renders from
  `cards.verification`, and the `review_queue` entry gate reads that same column
  (02-rules), so a payload that quietly omitted an unparseable one would show an
  agent a card with no declared gate. So `get_card`, `get_card_raw` and the
  compact `kabanai card show` projection answer `MALFORMED_COLUMN` alike, and
  since 2026-11-01 (KBN-49) so do the two **writes** that consult one card's
  column before deciding: `flag_card`, which must read the `flags` column it is
  about to rewrite, and the `done` gate inside `move_stage`, whose `spike`
  exemption consults `labels`; the set widened again the same day (KBN-50) to
  the two **scans** that consult a column once per row over a set of rows, whose
  shape this section settles below, and once more the same day (KBN-58) to the
  **claim** — `claim_task` and its terminal sibling `attempt claim`, whose
  `needs_human` guard consults the named card's `flags` before the claim writes
  anything. The membership is the claim that would **open** a lease: the
  live-lease guard answers ahead of that consult, so the holder's idempotent
  re-claim and a second caller's `ALREADY_CLAIMED` are answered over damaged
  `flags` text exactly as over well-formed text (KBN-61, the `claim_task` row
  above); the claim answers the code directly out of
  `attempts.service.claim`, and once more on 2026-11-02 (KBN-59) to the
  **infra-fix lookup** the `post_debrief`
  `env` routing runs to ask whether this project already holds an open card
  labeled `infra-fix` — a third **scan**, one consult of the stored `labels` per
  row of that project's cards, answering the code directly out of
  `attempts.service` and **propagating** it to the verb that made the lookup
  rather than swallowing it at the routing, which is why the `post_debrief` row
  above carries a clause of its own. That lookup's reached set is decided by
  where it stops, not by the project: it answers as soon as it finds an open
  `infra-fix` card, so its refusal names every damaged row a lookup **that found
  no such card** read, and the doc states no promise about rows the read never
  reached. The set widened
  once more on 2026-11-02 (KBN-60), and it is the first widening that reaches
  past the `cards` table: the two asks that consult
  `attempts.verification_results` join it — the debrief **history** both doors
  run (`get_attempts` and its terminal sibling `attempt history`, which consult
  that column once per attempt row of the one card the caller named and so
  answer as a **scan**, while the REST sibling `GET /cards/{key}/attempts`
  propagates the same refusal as its own 403), and the **`review_queue` entry
  gate** inside `move_stage`, which consults exactly one attempt row and so
  answers as a **consult**. Until then an undecodable report left the process
  rather than refusing the ask: the MCP door answered with no body at all, the
  terminal printed a traceback, and the gate raised out of `move_stage` naming
  nothing — none of which is a refusal this doc can hand a caller, which is the
  defect that card closes. The reason they take this code and not a new one is
  the fact KBN-49 named above, and no table changes it: what an ask is — read,
  scan, mutation — changes nothing about the row the board could not read. Which
  **column** an ask reads decides membership; which row that column belongs to
  changes only what the refusal has to **name**, and that is settled below rather
  than left to be inferred from a sentence written about card columns. The radius
  of the two attempt-column asks moved once more on 2026-11-02 (KBN-63), and it
  moved by **column** rather than by ask: the history scan, which had consulted
  `verification_results` once per attempt row, consults **three** columns of that
  same row from that day — `verification_results`, `pointers` and `usage` —
  because both doors started handing the last two over, and an ask that puts a
  stored value in front of a caller has to be able to read it. Nothing else about
  the shape moved: no ask joined the set, no name joined the code list, and the
  pair an attempt entry carries is still `{card, column, attempt}` sorted
  card key, then column, then attempt id. One attempt row can therefore appear in
  one `malformed` list once **per unreadable column** of it, and `count` stays the
  length of that list rather than the number of rows it came from. The
  `review_queue` gate's consult did not grow with the scan, and that is
  membership stated rather than drifted: the gate reads the report the gate
  checks and nothing else, so a damaged `pointers` refuses the history and stands
  in nobody's way at the gate. Reach
  stays a set this doc states, never a
  rule an ask infers for itself: those asks answer the code **directly**, and an
  ask that reaches one of those service calls from inside itself answers the same
  body through the call it makes — the escalation `post_debrief` performs on
  budget exhaustion flags `needs_human` through `cards.service.flag`, and
  `housekeeping`'s lease sweep escalates the same way (02-routing), so a card
  whose `flags` column cannot be read answers this code to whoever asked for a
  failure to be recorded. That inheritance is what the guard's place in the
  service buys, and it is stated here rather than left to be inferred. What sat
  outside the set until 2026-11-01 (KBN-50) is inside it now: an ask that
  consults one column **per row** over a set of rows — the queue, which reads a
  `ready` card's `flags` through `cards.service.pickable` before it picks
  (`next_task`, terminal `card next`), and a listing given a filter that reads a
  JSON column (`list_cards` and terminal `card list` with `label` or `flag`,
  whose label vocabulary comes from `repo.distinct_labels`). A scan answers this
  code **as a whole**: one row whose stored text will not parse refuses the whole
  ask. No partial answer was built — no verb hands back the readable rows beside
  a list of the ones it left out, no `skipped` field appears in any response
  body, and no name joined the code list above for the job. The other reading was
  weighed and refused, and the reason is written down rather than left out: a
  filtered listing and the queue are the channels an escalation arrives by and
  leaves by, so a scan that answered around damaged rows would be a place a card
  goes missing quietly. Only a **consult** is in the set, and the radius is
  stated rather than guessed: the compact row `list_cards` answers (`key, title,
  priority, stage, min_level`) parses no JSON column, so a listing that types
  neither filter still answers over a project whose rows hold damaged text, and
  the queue reads the `flags` of `ready` cards only — no other stage, no other
  column, and only the `ready` cards it reaches: a card an open `blocked_by` link
  already holds is out of the queue before its column is ever parsed. The cost of
  that is real and it is here instead of inferred: one `ready` card the queue
  reaches, whose `flags` text will not parse, shuts the queue **of its project**, and this section already records that a damaged `flags` column has
  no door-side repair (below, KBN-49) — so that queue stays shut until whoever
  holds the file re-types the column. Loudness is the price, and it is bounded to
  the rows a scan actually reads. Three orders are decided, because a scan holds
  several refusals at once. (a) The closed-set `flag` check runs **before** any
  column is read: the flag set is a registry this doc names and no scan can
  change it, so an ask already wrong by its argument does not pay for a read to
  learn so. (b) Damaged `labels` **outrank** `UNKNOWN_LABEL`, whose `legal` and
  `details.known` are built from exactly the rows the board cannot read —
  answering that filter refusal would ship a vocabulary the board made up. (c)
  Damage **outranks** a cut: the consult runs where the filters run, before
  `limit` cuts, so a small `limit` hides nothing. A refused scan answers no empty
  list and no `NO_TASK` either: each is a claim about the board, and a scan that
  read none of its rows cannot make either claim. A column that parses cleanly
  into the wrong JSON kind — `flags` holding `[]` where docs/03 declares an
  object, `labels` holding `{}` where it declares an array of strings, a
  `labels` array holding a number — has been inside the set since 2026-11-02
  (KBN-56), under the trigger at the head of this passage: one code, and the
  same `details` either half. The refusal now says which half it found. A
  consult keeps its two sentences apart — the sentence about text that will not
  parse, and a sentence naming the kind it did find (`an array`, `an object`, `a
  string`, `a number`, `a boolean`, `null`, `an array holding a number`) — and a
  scan keeps one sentence
  that names both halves at once, because its `details` already
  carry every damaged row its read touched, and no per-row kind was ever asked
  for. A single-card ask keeps the `details` it always had, the
  `card` and the `column` (a column of an **attempt** row adds one name to that
  pair, and the passage below settles which asks answer it and what the third
  name is). Which column of which card to re-type is the
  whole of the caller's fix, and for the columns `update_card` writes that fix is
  open to it — the repair is the same `update_card` call carrying well-formed
  text for that very column, since a replacement writes no reading of the value
  it overwrites. For `flags` it is not, and this card says so rather than letting
  that sentence stand over a column it does not fit: `flag_card` is the only ask
  that writes `flags`, `update_card` refuses the column as not editable (its
  refusal names `flag` as the route), and the flag ask reads the column before it
  can rewrite it — so the ask that could repair the damage is the ask the damage
  refuses. A `flags` row this build damaged is repaired repository-side, by
  whoever holds the file, which is the actor these docs have always assumed for
  stored damage; a door that could re-type one is its own card. Either way the
  refusal names the column, so nobody has to guess which one to fix. A **scan**
  answers one refusal naming **every** damaged row its read touched, and that is
  the shape its `details` take: `malformed` is a list of `{card, column}` pairs
  sorted by card key and then by column, `count` is the length of that list, and
  the message stays short — the count and the first pair — because completeness
  belongs in `details` and not in prose a caller has to parse. Naming them all in
  one refusal is a rule and not a courtesy: a damaged `flags` column is repaired
  by hand at the file, and nobody holding a file belongs in a retry loop that
  uncovers one damaged row per call. One scan that reads both a damaged `labels`
  and a damaged `flags` names both pairs in that one list. Both doors answer
  byte-identical bodies over one damaged board, which is what the one service
  call behind both doors buys.
  What a pair must name follows the row the
  damaged column belongs to, and this section states both shapes rather than
  letting a sentence written about **card** columns be read over an attempt
  column. A column of a card row keeps the pair it has always carried, `card`
  and `column`, and every ask named above answers exactly that pair, unchanged:
  the tests that pinned it before this widening are the record that it did not
  move. A column of an **attempt** row carries one name more — the **`attempt`**
  whose stored text will not parse — so a single-attempt consult answers
  `{card, column, attempt}` and a scan's `malformed` list holds pairs carrying
  `attempt` beside `card` and `column`, sorted by card key, then by column, then
  by attempt id, with `count` still the length of that list. Two alternatives
  were weighed and are recorded here as refused. Naming **only the card** names
  no row anyone can locate: `attempts` is the table this board's rows multiply
  in, a card carrying as many attempts as its budget allows, so a refusal
  stopping at the card would leave the caller to guess which attempt to look at
  — and the door that most often reads this column hands the caller the id of
  every one of those rows, which is the fact such a refusal would be hiding.
  Naming **only the attempt** is refused by the rule this doc states for every
  refusal: `details` carry what the caller can act on, and an attempt id the
  caller never typed is not something it acts on — `ALREADY_CLAIMED` names a
  **name** rather than an actor id, a `blocked_by` refusal names blockers **by
  card key** and never the ids the link rows store, and no tool of this door
  takes an actor id at all. So both go: the card, because the caller typed it
  and it says whose history to look in, and the attempt, because it says which
  row of that history is unreadable. `attempt` is not a new code, not a new
  setting and not a new pair for card columns; it is the same list carrying one
  more fact about a row that is not the one pointed at. The radius of each new
  ask is stated the way the queue's was. The history scan reads **every**
  attempt row of the card the caller named, guard **before** the `limit` cut, so
  order (c) above holds at this door as well and a small `--limit` hides
  nothing; it reads no row of any other card, and damaged text on another card's
  attempt refuses nothing here. The gate's consult reads the one row the gate
  reads, that card's **latest** attempt: an earlier attempt that parses does not
  rescue a damaged latest one, and an earlier damaged attempt does not refuse a
  move the gate never looked at. And the parse refusal **outranks** the gate's
  own `ILLEGAL_MOVE`, exactly as damaged `labels` outrank `UNKNOWN_LABEL` above:
  that refusal's `declared`/`not_ok` pair is built out of the very report the
  board cannot read, so answering it would ship a verdict list the board made
  up. A card whose latest attempt never closed with `outcome=success` still
  answers `ILLEGAL_MOVE` as it always did, since that check reads no JSON column
  at all. What stays unbuilt is recorded rather than implied: no verb of this
  build re-types one attempt's stored report, since `complete_attempt` writes
  that column at the close and nothing amends a closed attempt's row — so a
  damaged `verification_results` is repaired repository-side, by whoever holds
  the file, exactly as a damaged `flags` row is, and a door that could re-type
  one is its own card; no settings key joined the widening, because reading a
  stored column is not a tunable thing; and a `verification_results` that parses
  cleanly into the wrong JSON kind — an object where docs/03 declares an array —
  is **still open** on 2026-11-02, the very day the set grew to hold the wrong
  kind of a **card** column. The declared kinds belong to the card-column parse,
  and no `attempts` column joins that declaration, so this build refuses nothing
  over a wrong-kind report and changes nothing about the answers it already
  gives: the history hands the object back as the object it read, and the
  `review_queue` gate reads it as the empty report it iterates to. That is a
  verdict computed from a shape the board cannot vouch for, which is why it is
  recorded here as a question and not settled by a card nobody asked for. That
  question now spans **three** attempt columns and not one, on the day the scan
  grew to read them (KBN-63): the same unjudged kind holds for `pointers` and for
  `usage` as for `verification_results`, so an *array*, a *string*, a *number*, a
  *boolean* or `null` stored in any of the three parses, comes back to the caller
  as the value it is, and is refused by no read of this build — the declared-kind
  table stays the card columns', and no `attempts` column joined it. The reason it
  stays open is the reason the first half of that paragraph did: the history is a
  **copy**, and a copy that re-types what it read is exactly what this doc
  forbids, so settling it means designing what each of those columns is allowed to
  hold and saying so in docs/03 first.
  Two questions the widened scan cannot
  reach are recorded beside it, because a guard's radius is only as wide as the
  asks that run through it, and pretending otherwise is how a board starts to
  believe a column is safe; one of the two was answered the same day it was
  written, and both records stay, because a radius is only trustworthy with its
  history. (a) The history scan is **not** the only ask that
  reads `pointers`: `cards.service._debrief_line` parses that column bare to
  render a card payload's `Previous attempts` line (04-payload), and that render
  runs through neither `ScanColumns` nor `parse_attempt_column`. So one attempt's
  undecodable `pointers` text reaches a **card** read — `get_card`, and the
  terminal's `card show --payload`, which call the same service — with no
  `MALFORMED_COLUMN` in front of it, and a value that parses into a non-object
  reaches it as an attribute lookup that is not a refusal either. That is the
  KBN-60 defect answered for the history and still standing for the payload, and
  it is recorded, not settled: an answer there puts a guard in front of a payload
  **render line**, and those lines belong to 04-payload and to no card of this
  milestone. A repair verb would close it from the other side, and repair verbs
  belong to the KBN-49 family, not here. What narrowed the same day (KBN-65) is
  only the **supply**: with the close and the debrief both holding the outer-kind
  guard and the cap for this column, no verb of this build can store `pointers`
  text that will not parse or that parses into a non-object, so what still reaches
  that bare render is a row stored before those guards landed, or bytes written
  past the verbs by a hand in the file. The question above stands open for exactly
  those rows, and this card adds no read guard for them: a guard in front of a
  render line is 04-payload's to design, not a width card's to invent. (b) The two
  blobs are measured at the close as the cap's subjects `attempt.pointers` and
  `attempt.usage` (09-server-internals), while `post_debrief` **wrote** `pointers`
  as a required argument under no subject of that cap — so a failure report could
  store a `pointers` object no measured path would have accepted. That asymmetry
  is what this section recorded on 2026-11-02, and the **same day closed it**
  (KBN-65): one guard function and one cap subject now cover both writes of that
  column, each of them running before any part of the routing is written, so no
  write path of this build stores an unkinded or over-wide `pointers`, and 09's
  subject list still names exactly the writes that are capped — **one subject name
  for one column**, whichever verb files it. Closing the write does not answer
  (a): guard and cap sit on the writes, and the payload line still parses the
  stored column bare.
  A refused
  consult writes nothing of its own: the
  flag ask leaves the row's flags as they were, publishes no `card.flagged` row
  and bumps no `updated_at`, and the refused stage move keeps the card in the
  stage it stood in and writes no `card.moved` row (02-rules). The
  `review_queue` gate refused over an unreadable report is such a move, and this
  is where that sentence carries weight for KBN-60: the card stays in the stage
  it stood in, no `card.moved` row reaches the feed, and no attempt row is
  touched or rewritten by a read that could not read it.
  Unlike the other two codes this refuses the **board's own stored state**, not
  the caller's argument, and the argument the caller sent was fine; reusing
  `MALFORMED_ARGUMENT` would send it back over a call that needs no change, and
  reusing `ILLEGAL_MOVE` was considered and rejected — no move is illegal here,
  and nothing is undone by typing the column again. The `done` gate is where that
  rejection earns its keep (KBN-49): `in_review -> done` is a legal edge the
  caller chose rightly, so `ILLEGAL_MOVE` there would send it looking for another
  stage while the only broken thing is a column. The opposite shortcut is refused
  in the same breath: reading unreadable `labels` as *not a spike* would let the
  gate settle a card's fate on a value the board could not read, and this doc
  forbids that fallback everywhere else.
  `NO_JOB` joined the list with KBN-93: the job-services contract at the end of
  this doc reserved it ("it joins the list when those routes exist"), those
  routes are served, and the claim route answers it on an empty queue.
  `STALE_LEASE` and `NOT_LEASE_HOLDER` are one situation cut in
  two, and the cut is *whose lease was it*: `STALE_LEASE` — the lease the call
  meant to act on is no longer the live one on that card (it died, or an
  attempt started after it), so the agent must stop and re-read the card
  before doing anything else; `NOT_LEASE_HOLDER` — the attempt the call names
  was never this bearer's to act on (see *Closing belongs to the producer*
  below), which is a caller mistake rather than a race. A call about a dead
  lease answers `STALE_LEASE`, never a renewal — **and that sentence is about the
  calls it describes**: the renewal `heartbeat` asks for, and leaving
  `in_progress`, which belongs to a live lease (02-rules). Read wider it is false,
  and the close's answer belongs in the same breath: `complete_attempt` and
  `post_debrief` ask the attempt row's `status` and never read `lease_expires_at`,
  so in the window between a lease dying and housekeeping sweeping it — where the
  row is still `leased` and nothing else flips it (05-leases) — the producer's late
  close and late debrief **land**, carrying the `outcome` and the `failure_class`
  their author reported and no synthetic `timeout`. That is decided, not an
  oversight (KBN-66, 2026-11-04): the sweep's class is the one class silence
  permits, so refusing a report that arrived with a class someone actually saw
  would route the card on a fact the board invented, and the sweep reads only rows
  still `leased`, so the late report is never counted twice. What the sentence
  covers stays where it was: `heartbeat` asked to renew a dead lease, and the move
  out of `in_progress` by a caller who is not the last attempt's actor.
  `NOT_IMPLEMENTED` — the answer the one remaining declared boundary gave
  until M2 built it (`request_merge`, KBN-79) — is the one code that carries
  no `details` and no `legal`: the answer read no board, so it can name
  nothing. The boundary list is now empty — every row of the table above acts
  — and the code stays for the boundaries a later milestone may declare.
  `UNKNOWN_FLAG` and `UNKNOWN_LABEL` are the read-side siblings of
  `UNKNOWN_CARD`, and they name a filter value rather than an id: the
  `list_cards` row resolves a `flag` against the closed flag set of
  `flag_card` and a `label` against the labels this project's cards actually
  carry (M1 keeps no label registry), and a value neither set answers is
  refused by name — never with the empty list, which that row already
  reserves for "resolved, and nothing survived the filters". Their `details`
  carry the rejected value and the `known` list the caller can pick from, and
  `legal` repeats that list — the shape the flag refusals of `flag_card`
  already give (06-tools). Reusing `ILLEGAL_MOVE` for an unresolved filter
  name was considered and rejected: a read moves nothing, and a code that
  names a move would make the caller look for a move to undo.
  `INCOMPLETE_VERIFICATION` refuses neither an
  argument's grammar nor the store but the *coverage of a report*: the caller
  stated `outcome=success`, and its `verification_results` never name a command
  this card's `verification` column declares. Unlike the transport case of
  `MALFORMED_ARGUMENT`, this refusal read board state — the card row and the
  report side by side — so its `details` can carry facts the caller acts on:
  `missing`, the declared commands the report does not mention, and `declared`,
  the card's own set, which is the pair the `review_queue` entry gate names
  (02-rules). It answers **before** the attempt row is written closed, so the
  lease stays live and the actor completes *the same* `attempt_id` with the
  full report: a completed attempt is the audit record the idempotency rule
  below keys on, and no verb amends its report afterwards, so a gap caught
  after the close costs the card a whole second attempt while the same gap
  caught here costs only the command it skipped. Only `outcome=success` is
  asked; `failure` and `partial` close uncovered on purpose (02-routing), and
  what is asked is presence, not verdict — a command reported with `ok: false`
  was named honestly and closes, because the demand that each declared command
  actually *passed* belongs to the `review_queue` door, which stays the
  backstop for whatever a close let through. Reusing `ILLEGAL_MOVE` for it was
  considered and rejected: the caller's fix is to run a command and re-send the
  same call, not to undo a move.
- **Idempotency**: `complete_attempt`, `post_debrief` and `heartbeat` are
  idempotent per `(attempt_id)` — safe to retry after a network failure, and a
  second call on an already-closed attempt answers the same thing the first
  outcome implies rather than writing another row. `claim_task` is not idempotent
  *per attempt*: it takes a card and returns an attempt id, so a retry has no id
  of its own to be idempotent about. The two ways a claim gets retried are answered
  differently, and the cut is *who is retrying*. The actor that already holds the
  live lease on that card gets **that lease** back — same row, no second insert,
  no second `attempt.started`: the holder is the only caller that provably means
  the same call, and refusing it would send an agent off to find an attempt id it
  was already given. Anyone else gets `ALREADY_CLAIMED` naming the live lease
  (05-pickup) — a fact the caller can act on: stop. What stays forbidden is a claim
  that *creates* a second live lease; 10-M1's "exactly one winner" is what forbids
  it, and the mechanism is the live-lease check re-run *inside the same write
  transaction* that inserts the attempt, with the write lock already taken. No
  unique index can back that up, because "at most one live lease" is not an
  expressible constraint (09-enforcement).
- **Closing belongs to the producer.** `complete_attempt`, `post_debrief` and
  `heartbeat` act on an attempt the *bearer* produced; naming another actor's
  `attempt_id` answers `NOT_LEASE_HOLDER` — an MCP tool takes no actor argument, so the
  bearer is the only caller there is, and closing someone else's attempt would audit an
  `attempt.completed` no session made. docs/02's reviewer rule mirrored for closing.
  A human re-debriefing an older row by hand is the exception the CLI serves; an agent
  is not.
- **No raw SQL, no direct table access** through MCP. Everything goes
  through tools so invariants (leases, state machine, levels) hold.
- **Declared, not built.** A tool docs/06 declares but does not build keeps
  its signature in the table above — the cards and the 02/07 prose already
  reference it — and is installed on the door, so a client discovers the
  boundary instead of guessing that a missing tool is a bug. It answers
  `NOT_IMPLEMENTED` until M2 builds the service behind it, and reads no board
  at all: an argument checked there would be a partial rule, and the doc
  promises a boundary is not one. A tool that answers `NOT_IMPLEMENTED` writes
  nothing. The level and role gate such a row declares is *not* enforced at
  the boundary: an L1 agent calling a declared row gets `NOT_IMPLEMENTED`, not
  `LEVEL_REQUIRED` — a refusal either way, never a silent pass.
  `record_review` left this list when M2 built the review service behind it
  (KBN-73): its row's gates are enforced now, and docs/05's sentence about an
  L1 caller is true of the built tool. `create_subtask` left it the same way
  when M2 built the child mint behind it (KBN-74): its row's level gate is
  enforced now — an L1 agent calling it is refused `LEVEL_REQUIRED` by the
  board's own check — and the example above moved to a row that is still a
  boundary. `split_card` left it the same way when M2 built the split behind it
  (KBN-75): its row's level gate is enforced now — an L1 agent calling it is
  refused `LEVEL_REQUIRED` by the board's own check, pinned in
  tests/test_split_card.py — and the example above moved to a row that is still
  a boundary. `request_merge` left it the same way when M2 built the merge
  grant behind it (KBN-79): its row's gates are enforced now — an L1 agent
  calling it is refused `LEVEL_REQUIRED` by the board's own check, pinned in
  tests/test_request_merge.py — and with it the list is **empty**: every tool
  the table above names is built, the example above has no row left to move to,
  and `NOT_IMPLEMENTED` names no installed tool.
- **`blocked_by` is a link, not a flag.** `flag_card` with
  `set: {blocked_by: card_key}` writes a `card_links` row of type
  `blocked_by` (02-lifecycle: blocked is expressed by a link). The flags
  `needs_human`, `risk`, `suggest_split` are what `clear` accepts — and
  because a link is not a flag, its removal is a different call:
  `unlink_card` (06-tools). A link write is checked while it is written, not
  patched later: a self-link, a duplicate of a link already recorded, a pair
  from two projects and a `blocked_by` cycle all answer `CONFLICT`, since a
  graph that lets those in has no legal move left on the cards inside it.
- **Agents use plain terminal git, never MCP git tools** (there are none).
  MCP ingests *reported* state (`report_branch_state`) — and merge
  *authorization* (`request_merge`) only from M2, since that tool is
  declared-not-built at M1 (above). So who physically pushes or merges: at M1
  the agent's own terminal, with **no board grant to wait for** because the
  board grants nothing yet; the stop is the review gate and a human reviewer
  (02-reviews, 07-mvp). From M2 the wrapper executes the contract this tool
  hands out, and the git-host receive hook makes the `kaban/*` namespace real
  (enforcement, 07-layout, 10-M4).
- There is no `search_code` tool: agents grep their own worktree. A
  server-side mirror + search is an optional later extra (10-candidates).

## Job-services REST contract (not MCP)

**Served, board side** (KBN-93, M5). The shape was written down once here so
the queue table (03), the `jobs:*` scope vocabulary (03-notes) and this
contract stop moving; the routes belonged to the milestone that builds the
service behind them — the translation service is M5 (10-M5), CI and embeddings
are candidates. The board-side half has landed: the enqueue rule of 03-notes
(canonical hash changed at refinement, under `translation.mode != off`), these
three routes, and the result store into `cards.i18n`. The consumer — the
external process that claims, translates and posts the result — has landed
with this milestone's service card (KBN-94): `services/kabanai_translation/`,
shaped exactly like the agent runners (09-external-work), an HTTP client of
these routes and never a writer into server tables. The server never
translates (09-external-work). These are not board routes, and that does not
contradict the read-only REST rule under *Two doors, one service layer*: that
rule describes the board routes.

Non-agent workers (the translation service, now served; CI and embeddings
later) use a small REST surface with `jobs:*`-scoped tokens:

```
POST /jobs/translations/claim        → {job:{id, card_id, lang, src_hash,
                                            source:{title, description}},
                                            settings:{mode, model, endpoint}} | NO_JOB
POST /jobs/translations/{id}/result  → {title, description}   # stored into cards.i18n
POST /jobs/translations/{id}/fail    → {error}                # retried until max attempts
```

The served contract fills the holes the reservation left, one reading each.
The claim answer also carries the project's resolved translation settings —
the delivery 09-external-work's "per project settings" named but this
contract never shaped: the consumer never opens the board DB, so the loop
maps `translation.mode` onto its provider from the answer and the board's
deep-merge chain stays the single source of truth (KBN-94's recorded reading
— a hole filled: the reservation named the settings' source, never their
delivery). The `/jobs/translations/*` family answers a bearer carrying the
`jobs:translate` scope — 03-notes' vocabulary at the one kind the CLI's own
minting example names — and `SCOPE_DENIED` otherwise; a bearer naming no
project is `SCOPE_DENIED` too, because a claim scans the queue of the
project(s) the token's `project:` scopes name (tokens are minted inside a
project context, so that is normally the issuing project). `result` and `fail`
name a job by id — `UNKNOWN_JOB` when the queue never made one — and refuse a
job that is not leased (`CONFLICT`, naming its status): the row's status is
asked and the lease stamp never read, the late-close semantics of
06-conventions applied to the queue. The result is validated against the
card's own caps (`limits.title_chars`, `limits.description_words` — `BUDGET`,
never truncated) and stored under the job's own `src_hash` through the cards
module's service: `cards.i18n` is the cards module's column, and the one write
path (09) is why the jobs module asks for that write instead of making it. A
fail bumps `attempts`, re-queues the job until `translation.max_attempts`,
then lands it `failed` with the error (03-notes).

Claiming uses the same atomic claim/lease/TTL machinery as `claim_task`
(05-leases) — the same *machinery*, which is why the queue table is shaped
like `attempts`; jobs are idempotent per `(card_id, lang, src_hash)`. An empty
queue answers `NO_JOB`, the sibling of `NO_TASK` in the Conventions list, and
every refusal on these routes carries a named code in the body with the
transport's status in front of it (09-enforcement) — the two doors render the
services' answers unchanged, these included.
