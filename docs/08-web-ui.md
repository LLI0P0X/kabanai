# 08. Web interface

The web UI is for **humans**: supervising agents, handling escalations,
doing refinement/review work directly, and configuring projects. It is not a
general-purpose project management tool — it exposes exactly what the
automation needs a human to see.

## Pages

### Board (default)
- Columns = the 7 stages. Swimlane toggle by `domain`.
- Cards show: key, title (in user's `default_lang` when an up-to-date
  translation exists, else English + "stale translation" badge), priority,
  `min_level` chip, flags (`needs_human`, `risk`, `suggest_split`), the
  special labels (`risky`, `spike` — labels, not flags, 04-fields) and the
  blocker count, a
  **branch-staleness badge** (reported branch state older than the card's
  last attempt — the honest consequence of report-only git state, 07-layout)
  and a live lease indicator (who works, TTL countdown).
- **Needs human overlay**: a persistent filter chip — a separate view of
  escalated cards, not an eighth column.
- Drag between columns = `move_stage` for humans only, subject to the same
  state-machine validation the MCP API enforces.

### Card detail
- Tabs: **Spec** (canonical EN + translation side-by-side, acceptance
  checklist), **Attempts** (timeline of debriefs: outcome, failure class,
  usage, links to transcript files and commits/branch), **Activity**
  (event feed for the card), **Config** (priority, min_level, domain,
  labels — owner/maintainer can edit; agents' edits are shown as events too).
- Actions: claim (human lease), flag/unflag needs_human, lower min_level
  (auditable; it does **not** reset the attempt-budget window, 02-attempt-budget),
  split into subtasks (opens a small editor
  that calls `create_subtask`), **mark merged** (branch + head sha form: the
  human-side writer for `report_branch_state`, covers merges done by hand in
  plain git, 07-merging), request translation refresh.

### Agents
- Registry: status (`idle|working|paused|offline`), level per project,
  model, last seen, live lease.
- Per-agent stats: attempts completed/failed, failure class histogram,
  tokens + cost (from `attempts.usage`), reported-vs-observed verification
  divergence count (07-gate).
- Actions: pause (excluded from `next_task`), rotate token.

### Skills
- Markdown editor with versioning (`skills.version`), scope (workspace
  shared vs project), sha display. This is the library runners sync from
  (05-runner).

### Project settings
- Form **generated from the settings schema** (`core.config.ProjectSettings`,
  09-config) — new config keys appear in the UI automatically, no per-key
  frontend work.
- Repo URL / execution targets, branch prefix, default branch.
- Limits & escalation: card payload budget, debrief caps, lease TTLs,
  attempt budget per level, risk defaults.
- Models per stage: `refinement`/`in_review` may use a stronger model than
  `in_progress`.
- Translation: `off | api:<endpoint> | local:<ollama model>`.

### Costs (dashboard)
- Cost per project / per agent / per card over time; top cards by tokens
  (finds the tasks that keep failing — prime candidates for re-spec).

## Live updates

All mutations land in `events`; the UI subscribes to a per-project SSE
stream (`GET /projects/{ref}/events/stream?after=<last_id>`, cursor =
`events.id`; the route is project-scoped like its REST siblings, and the
bearer rides the `Authorization` header — `EventSource` cannot carry it,
09 Stack. **KBN-82 amendment:** this file used to name
`GET /events/stream?project=<id>`; the project-scoped route is the one the
code pins and the tests drive, and the doc was amended to it as a spec
change). Card views, board badges and lease countdowns update without
polling. SSE is also how a human watches an attempt "go live": transcript
tail is **not** streamed through the board (transcripts are files —
05-runner); the UI links to the file path and, M3+, adds a simple tailer.

## Auth

The login door is `POST /auth/login` (`{name, password}`, the actors router —
the module that owns the `humans` table): correct credentials set a session
cookie, wrong ones are refused `BAD_CREDENTIALS` (06-conventions) without
naming which half failed — an unknown name, an agent name, a human with no
password set and a wrong password all answer the same body, because a refusal
that said which half failed would be a user-existence oracle.

The password is set at the terminal: `kabanai human password <name> --project
<ref> --password <text>` hashes it before the write — the stdlib KDF is PBKDF2
(`hashlib.pbkdf2_hmac`); the algorithm, the iteration count and the salt width
are named keys (`auth.hash_algorithm`, `auth.hash_iterations`, `auth.salt_bytes`,
09-config) — into `humans.auth_hash`, and the row carries the hash only, never
plaintext. The write is one transaction with an `actor.password_set` event
(the humans row is global; the event carries the project the act was named in,
03-notes). A stored hash is self-describing (algorithm, iterations, salt), so
moving a key re-hashes only new writes and never locks an existing one out.

The session cookie is signed — HMAC-SHA256 over `auth.session_secret` (09-config:
unset, the server generates one at startup and holds it in process memory, so a
restart ends every session and a multi-process deployment names the key) —
`HttpOnly`, `SameSite=Lax`, `Path=/`, and a session cookie: it dies with the
browser. It carries the actor's id, never the password or the hash. It
authenticates the UI's REST doors — the routes the page calls — alongside the
pasted bearer, which keeps working unchanged; its reach is the projects its
actor belongs to, though: the membership row (05) is the cookie's reach, the
bearer-scope analogue — a cookie naming an actor who is not a member of the
project the route acts on presents nobody for that project and falls through
to the bearer, exactly as a cookie that does not verify does, and a member
without the role a door needs is refused, not fallen through. It never
authenticates an MCP tool call (API/MCP auth is always token-based: 03-ddl
defines the `api_tokens` table; 03-notes names the `jobs:*` scope vocabulary),
and the jobs routes stay `jobs:*`-token-only.

Single-user mode stays first-class: a deployment with no password set runs
exactly as it did — the single human actor is provisioned via CLI (`kabanai
human add`), the UI runs behind it without login, and the paste-bearer path is
untouched. The page's prompt screen carries both ways in: the login form
(name + password) and the paste-token form. Invitations are deferred until
needed (10-M5): no verb, no route.

### Future (not MVP): approval inbox

A candidate companion to static permission allowlists (09-security): agent
CLI permission prompts for dangerous commands surfaced as a web inbox —
one-click approve/deny, answer routed back to the waiting session through
a thin bridge (same external-service shape as translations). This turns
"targeted sudo allowlist" into interactive human oversight without giving
agents a shell on someone's screen. Not built until the need is real
(10-candidates); nothing in the MVP schema anticipates it beyond the
`events` table being able to carry such rows.
