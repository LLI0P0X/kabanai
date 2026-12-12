# 04. Card specification

A card is a **specification, not a narrative**. The primary consumer is an AI
agent in a fresh session with zero prior context. Everything on the card must
earn its tokens.

## Cardinal rules

1. **Canonical fields are English**: `title_en`, `description_en`,
   `acceptance[].text`, `docs_notes`, debrief `summary`. Agents only ever
   read English. Humans see localized copies generated at refinement time.
2. **Pointers over prose.** Reference files by path, commits by SHA,
   transcripts by URI. Never inline diffs, logs or transcript excerpts into
   the card.
3. **Self-sufficiency test** for `ready`: a new session that reads only the
   card payload (below) must be able to start working without asking
   questions. If not, the card belongs in `refinement`.
4. **Hard but configured budgets** (keys in 09-config, per-project
   overridable): card payload ≤ `limits.card_payload_tokens` (default
   1200), description ≤ `limits.description_words` (default 400), inlined
   history = latest `limits.debriefs_in_payload` debriefs (default 3).
   Over-cap payloads are **rejected with `BUDGET`**, never silently
   truncated — the producer must compress. The count is taken over the
   *rendered* payload the tool would have returned: header, section labels,
   the blockers line and the inlined debriefs all count, so the cap bounds
   what an agent receives rather than the fields behind it. The count uses
   the project's tokenizer when one is configured (`KABANAI_TOKENIZER` names
   a module whose `encode` returns the tokens — `core.limits.TOKENIZER_MODULE_ENV`)
   and otherwise `ceil(chars / core.limits.FALLBACK_CHARS_PER_TOKEN)`. That
   fallback rounds the *division* up, which is all it promises: it is a
   model-free width guard, **not** an upper bound on any real tokenizer's
   count — text denser than 4 characters per token (short words, CJK)
   measures low against the real model. A project that needs the model's own
   budget configures a tokenizer. What never depends on the estimate is the
   guarantee: a refused payload is refused whole and quotes both numbers.

## Field reference

| Field | Type | Notes |
|---|---|---|
| `key` | text | `KBN-42`. Stable human/agent reference, used in commit messages |
| `title_en` | text | cap `limits.title_chars` (default 80), imperative: "Add retry with backoff to upload client" |
| `description_en` | text | What & why. Cap `limits.description_words` (default 400). No implementation essays — that is what `docs_notes` is for |
| `acceptance` | JSON | `[{id, text, verify}]` — see below |
| `verification` | JSON | `[{cmd, note}]` — shell commands that must pass; the review anchor |
| `context_pointers` | JSON | `[{path, note}]` — files/modules where the work lives. The context-economy lever: the agent opens these instead of exploring the repo |
| `docs_notes` | text | Refinement output: "work in `internal/upload/`, follow pattern in X, do not touch Y". Agent-facing guidance |
| `priority` | int 0–3 | 0=P0. Tie-break by `created_at` asc |
| `min_level` | int | Claim eligibility. Bumped by escalation (02) |
| `domain` | text | Routing: `code`, `devops`, `docs`, `research`, `infra`. Executor pools filter by it |
| `labels` | JSON array | Free-form. Special labels: `risky` (human review required), `spike` (research, no branch needed) |
| `flags` | JSON | `needs_human` (bool), `risk` (`low|medium|high`, default per project settings), `suggest_split` (bool) — see below |
| `branch` | text | Primary branch, set at refinement (07-git) |
| `links` | derived | `blocked_by` / `parent` / `split_from` / `relates`. Blockers must be `done` to be claimable |

## Flags

`flags` is a JSON object column holding exactly three keys — `needs_human`
(bool), `risk` (`low|medium|high`) and `suggest_split` (bool). Flags are never
stages (02-lifecycle): a flagged card stays where it was. `blocked_by` is a
link, not a flag (06-mcp-api).

Two doors write them, and one service call is the whole of the ask
(06-mcp-api `flag_card`): the MCP tool, and the terminal verb
`kabanai card flag <key> --actor <name>`, which takes repeatable
`--set NAME=VALUE` and `--clear NAME` — **one flag per entry**: each `--set`
names exactly one key and its value, each `--clear` exactly one key, and an
entry that tries to carry two flags is not split, it arrives at the service as
one name and the service answers. An entry with no `=` at all is a grammar
error, answered by argparse usage text on stderr with exit 2 — the same answer
`kabanai card next` gives for a missing `--project` — and not a code of
06-conventions.

The terminal converts spelling only: `true` and `false` become booleans, every
other value travels as text. It holds **no rule of its own**, so an unknown
key, a non-boolean value, a `risk` outside the three levels and a damaged
`flags` column all answer `cards.service.flag` verbatim — the same body the MCP
door answers — and clearing `needs_human` is a human move at both doors.
`--set blocked_by=<key>` travels through the same call and is routed to the
link writer (06-mcp-api); the link has its own undo, `unlink_card`.

## Acceptance criteria

Each item is independently checkable:

```json
[
  {"id": "a1", "text": "Upload retries 3 times with exponential backoff on 5xx", "verify": "test"},
  {"id": "a2", "text": "Retry counter exposed as upload_retries_total metric",   "verify": "manual"}
]
```

`verify`: `test` (a named test or command covers it), `command` (checkable by
one of `verification` commands), `manual` (reviewer judgment). Reviews emit a
per-id verdict (02-reviews).

## i18n

- `i18n` column: `{"ru": {"title": "...", "description": "...",
  "src_hash": "<sha256 of canonical at translation time>",
  "translated_at": "..."}}`.
- Staleness is computed by comparing `src_hash` with the live
  `canonical_hash`; the UI shows a warning badge. Translation jobs are
  **enqueued only at refinement or explicit refresh**, never automatically
  on every canonical edit, to keep drift visible.
- **The server never calls a model to translate.** A canonical change
  enqueues `translation_jobs` rows; the external translation service
  claims and completes them (09-external-work, 06-jobs). Provider config
  (`api` | `local` ollama) lives in project settings and belongs to the
  service, not the server. Machine-translated text is marked in the UI.
- Agents never read localized fields. Acceptance items are not translated
  in v1 (review verdicts reference ids, so humans can read English ids with
  a side-by-side view later).

## Attempt debrief

Every attempt ends with exactly one debrief object. In the runner-less MVP
the agent writes it itself — the fallback is lease expiry + auto `timeout`
debrief (05-mvp). Once the wrapper exists it fills the gaps an agent left
(05-runner).

The auto debrief is **not** an exception to the sentence above. Lease expiry is the
closure path the runner-less MVP relies on, and the next session reads its
result through `get_card`, whose "previous attempts" section is rendered from
the `attempts` columns — so the housekeeping sweep writes `failure_class` and
`summary` (from `guidance.timeout_debrief`) onto the row it closes, and the
`attempt.debriefed` / `attempt.expired` event rows are the *feed* copy of the
same fact, never its only copy. A debrief that exists only in the event table
is invisible to the attempt that follows, which is the whole point of the
product.

The schema below is what those `attempts` columns store:

```json
{
  "outcome": "failure",
  "failure_class": "too_hard",
  "summary": "Implemented backoff in uploader/client.py but the streaming path in uploader/stream.py fights the retry wrapper; needs a Uploader protocol change first.",
  "pointers": {
    "branch": "kaban/KBN-42-upload-retry",
    "commits": ["9f2c1ab"],
    "transcript": "runs/2026-10-27/KBN-42-a4f3.jsonl",
    "files": ["src/uploader/retry.py"]
  },
  "usage": {"input_tokens": 41200, "output_tokens": 7800, "cost_usd": 0.62, "seconds": 640},
  "suggestion": "Split: subtask 'introduce Uploader protocol' is independent and L1-sized."
}
```

Rules:

- `summary` cap: `limits.debrief_summary_tokens` (default 500), enforced
  server-side on every write; the wrapper (once it exists) also checks
  before prompting. Overlong text is rejected, not truncated silently —
  the agent must compress.
- `failure_class` enum drives routing (02-lifecycle table). `outcome` is
  `success` | `partial` | `failure`: `partial` means part of the spec landed
  (it should be followed by a split into siblings — `split_card`, M2) and it
  charges the attempt budget like a failure does (03-notes gives the counting
  predicate; nothing un-charges it).
- `verification_results` are **not** part of the debrief object:
  `complete_attempt` writes them onto the attempt row (03); the reviewer
  re-runs the same commands (07-gate).
- The latest `limits.debriefs_in_payload` (default 3) debriefs are rendered
  into the agent card payload, **latest first**, under a "Previous attempts"
  section. Access to older ones
  and to full transcripts is an explicit MCP call (`get_attempts`), used
  only when the agent decides it needs archaeology.
- Success debriefs are also written — they record what landed where, which
  keeps `docs_notes` refreshable at the next refinement.

## Agent-facing payload (`get_card` response)

```text
CARD KBN-42 [ready] domain=code priority=P1 min_level=1
TITLE: Add retry with backoff to upload client
DESCRIPTION: ...
DOCS: work in src/uploader/, follow pattern in src/downloader/retry.py
CONTEXT: src/uploader/client.py (upload entry), src/uploader/stream.py (streaming path)
ACCEPTANCE: a1: ... (verify=test) | a2: ... (verify=manual)
VERIFICATION: $ uv run pytest tests/uploader -q && $ ruff check src/uploader
BRANCH: kaban/KBN-42-upload-retry (created, based on main)
BLOCKERS: none
PREVIOUS ATTEMPTS (latest first):
  [failure/too_hard] ...summary...  (transcript: runs/...)
```

This flat text form is intentional: cheaper for the model than raw JSON and
harder to misparse. The JSON form remains available (`get_card_raw`) for
tooling that needs to act on fields programmatically.
