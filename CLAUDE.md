# Working rules for agents implementing kabanai

These rules apply to every session that touches this repository, whoever opened
it. They are the board's own quality bar, applied to the board's own code.

## Read before writing

Order that pays off: `task.md` (what this milestone owes) → `docs/02` (stages
and routing) → `docs/03` (schema) → `docs/06` (the tools an agent calls) →
`docs/09` (architecture, config, enforcement) → `docs/10` (the milestone you are
in). `docs/m0-cli-drive-through.md` and `docs/mcp-sdk-2.3.0-recipe.md` are
**records, not specs** — they describe what was observed, and they may be
outdated.

The code is already partly built. Your job on most cards is to extend or repair
a specific behavior, not to re-shape the tree. `git log --oneline` before you
start: another card may already have landed the helper you are about to write.

## Docs are the specification

`docs/*.md` in English is the wording authority. Where code and docs disagree,
docs win **until they are deliberately amended**. So every doc edit is a
decision you must be able to name, in this order of legitimacy:

1. filling a hole the docs actually have;
2. fixing a contradiction between two doc passages;
3. changing the spec so it matches the code.

(3) is allowed, but it is a *spec change*, not a correction: say so in the
commit body and in the card's debrief or comment. What is never allowed is a
silently rewritten rule — a paragraph adjusted until it describes what the code
happens to do. If you cannot tell which of the three you are doing, you have not
understood the rule yet: re-read the section, or leave the card in `refinement`.

When a doc names a mechanism, the mechanism has to exist. A cross-reference
like `(07-mvp)` must point at a heading that is really in that file; a setting
named in prose must be a real key in `core/config.py`; a tool in the docs/06
table must be registered or marked **Declared, not built**. Grep for your own
references before you commit.

## Russian mirrors are not yours to touch

`docs/ru/` is a translation mirror maintained by the human maintainer, from the
English text. **Do not read it and do not edit it** — not to check a phrase, not
to "fix" a drift, not to keep it in sync. The only session that may change
`docs/ru/` is one the maintainer explicitly tasked with translating, and even
then it changes mirrors only — never the English file in the same commit. If
nobody told you that you are doing translation work, you are not that session. Agents editing translations produce
mirrors that agree with the code and disagree with the English, which is the
worst possible state for a spec.

The English doc is the authority; if you change it, its RU counterpart is now
stale, and that is expected. One exception you must respect rather than work
around: `tests/test_migrations.py` asserts that the RU copy of the schema names
the same tables, columns and indexes as `docs/03`. If you change the DDL in
`docs/03`, that test may go red and **you are not allowed to fix it by editing
`docs/ru/`**. Leave the failure in place and name it in the debrief — the RU
sync is the maintainer's act, and a red test that names a real gap beats a green
one you were not permitted to earn.

## No magic numbers

Every operational constant is a named setting resolved by deep-merge
(`projects.settings` → system config → defaults), defined in the Pydantic models
in `core/config.py`. Not a literal in a service, not a default in a signature,
not a timeout in a test that should be reading a setting. When you add a key:
add it to the model, document it in the `docs/09` table, and keep the models
closed (`extra="forbid"`) so an unknown key fails loudly instead of being
ignored.

## One write path

- Writes go through a module's **service layer** only. SQL lives in that
  module's `repo.py`. Cross-module reads are fine while there is one database;
  writing into another module's tables is not.
- Events go through the event bus with a **registered type**. The bus enforces
  ownership (`EVENT_OWNERS`): a type another module owns, or a payload that is
  not the registered shape, raises. If you need a new event type, register it in
  `events/types.py` with its shape and its owner module first.
- Every mutation is one transaction: the row change, the `events` insert and the
  `cards.updated_at` bump together. An event row is the feed copy of a fact; the
  fact also lives in columns. A debrief that exists only as an event row will be
  lost by the next query that wants debriefs.

## Refusals are part of the contract

Unknown id, wrong level, dead lease, over-cap text, illegal move — each has a
**named code** in `docs/06`, and the transport carries it (HTTP 403 for REST,
tool error for MCP) with `details` that let the caller act. Never invent a
silent fallback: no truncating an over-cap payload, no defaulting a missing
project, no returning success for something that was refused. If no existing
code fits, add it to `docs/06` first, then to the error module.

`NOT_IMPLEMENTED` is a real answer for the declared-not-built tools: no board
read, no write, no partial validation. Do not build half of an M2 feature so
that its tool can answer something cleverer.

## What the server must never do

No git subprocesses, no repository clones, no git-host credentials, no model
calls, no translations in the server process. Git state arrives as **reports**
(`report_branch_state`), and the board's `done` gate reads that ledger.
Transcripts are files with pointers, never blobs in the database.

## SQLite is not forgiving

- `PRAGMA foreign_keys` is **per connection** and off by default: set it where
  `core.db` opens a connection (write and read alike), not only in the migration.
- A read-then-write ("is there a live lease for this card?") must open its write
  transaction **immediately** (`BEGIN IMMEDIATE`) and re-check the guard inside
  that transaction. Deferred transactions let two claimants both read "no lease".
- "At most one live lease per card" is not expressible as a unique index: a dead
  lease keeps `status='leased'` until housekeeping flips it. The guard is
  load-bearing. Do not "improve" it with an index.
- Never run a migration against `data/kabanai.sqlite` — that is a live board.
  Tests build their own file; probes use a temp path, and a read-only inspection
  opens the file in `mode=ro`.

## Tests are the proof, not the decoration

A rule that says "exactly one winner" is proven by two claimants racing for
real, not by asserting that a guard exists. A rule that says "never truncates"
is proven by asking for an over-cap payload and reading the refusal. Prefer
end-to-end walks (claim → work → close) over unit calls that reimplement the
scenario in the test body.

Before you close a card:

```console
$ uv run ruff check .
$ uv run pytest -q
$ uv run pyright
```

All three clean, or the debrief says exactly what is not and why. Never weaken,
skip or rewrite an assertion to make it pass — the test is usually describing a
bug you are about to ship. Report it instead.

Grep for verification with `-E`: `grep -rnE 'claim|lease' backend tests`. Without
`-E` the `|` is literal and the empty result will lie to you.

## Scope discipline

Build what the card's acceptance criteria say, at the milestone the roadmap puts
them in. Splitting, review machinery, merge grants, the runner wrapper and
translation are later milestones; at M1 they are declared and refused. If the
doc is ambiguous, choose the narrower reading, implement it, and write the
ambiguity into a card comment or `docs/10` open question — do not implement both
readings.

Multi-project and multi-user columns are deliberate even while one human uses
the board. Keep scoping every query by project, keep attributing every write to
an actor, and never add a table that cannot say which project it belongs to.

## Git protocol for this repo

- Branch: `kaban/<KEY>-<slug>` (lowercase slug, ≤ 4 words). Register it with
  `link_branch` and report its state honestly: `merged` means the commit is an
  ancestor of the default branch — check with
  `git merge-base --is-ancestor <sha> main` before you report it. A card closed
  on a branch nobody merged is the single most expensive lie this board can
  carry, because the `done` gate trusts your report.
- Commit message: `kaban(KBN-42): what changed`, plus the
  `Kaban-Attempt: <attempt_id>` trailer.
- No force-push; rebase-into-branch by merging the base in.
- Stage with explicit pathspecs, never `git add -A`. This checkout is shared:
  another session may be mid-card in the same working tree. Run `git status`
  before you stage and commit only files you edited yourself — your doc edits
  belong to your commit, and someone else's half-finished module does not.
- Commit only when the card's acceptance criteria are met; push and report
  `pushed` before you claim the next card.

## Report state honestly

`complete_attempt(outcome=success)` requires the card's `verification` commands
to have actually been run, with their results. A session that is out of time,
out of context, or stuck files `post_debrief` with the real failure class before
it ends — the next attempt is cheaper because this one told the truth. Never
close another actor's attempt; `NOT_LEASE_HOLDER` is correct there. If the card
cannot be finished, say which class it is (`spec_unclear`, `env`, `test_fail`,
`timeout`, `other`) and what you tried; that routing is how the board escalates
instead of retrying the same mistake.
