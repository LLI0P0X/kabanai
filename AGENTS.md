# Working rules for agents implementing kabanai

These rules apply to every session that touches this repository, whoever opened
it. They are the board's own quality bar, applied to the board's own code.

## Read before writing

Order that pays off: `docs/02` (stages and routing) → `docs/03` (schema) →
`docs/06` (the tools an agent calls) → `docs/09` (architecture, config,
enforcement) → `docs/10` (the milestone you are in).
`docs/m0-cli-drive-through.md` and `docs/mcp-sdk-2.3.0-recipe.md` are
**records, not specs** — they describe what was observed, and they may be
outdated.

The code is built through M5 (docs/10). Your job on most cards is to extend or
repair a specific behavior, not to re-shape the tree. `git log --oneline` before
you start: another card may already have landed the helper you are about to
write.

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

## Editing docs is expected; the translation is not yours

The docs are yours to edit — no special tasking, no permission to ask for. The
originals live in git, so a doc edit you regret is a `git diff` and a revert
away; nothing about the safety of editing justifies a ban. What needs discipline
is *why* a passage changed (the three legitimacies above).

`docs/ru/`, and any other translation directory, is **not yours**. Do not read
it for answers: a mirror that lags the English describes an older spec, and
reading it is how a careful agent gets confidently wrong. Do not edit it either,
not even the parts that are not prose — a DDL block copied into `docs/ru/03`, a
path, a setting name. A lagging mirror is the **designed state**, not a defect:
the translation is its own card, with its own branch and an actor who works in
the target language, dispatched once the English has settled. A developer agent
usually knows English; that is a fact about the worker the board plans around,
not something to work around by hand.

A mirror translates **prose, not names**. The test is a question about
reference, not spelling: a word keeps its source-language form when the
sentence is using it to refer to something this system names. The names are an
identifier you could grep for — a setting key, a tool name or CLI verb, a
stage, a status, a table or column, an event type, a path of any kind (a doc
reference, a file, a directory), a milestone label — or the label the docs give
one specific piece of the board's own machinery, running now or specified to
run (`heartbeat`, `housekeeping`, `backstop`, `kill switch`, `health check`);
both keep the source language exactly as the original writes it. Those five are
examples, not the boundary: a word missing from the list is neither
automatically prose nor automatically a name, and the test above decides it —
one occurrence at a time, because the same word can go either way. Where a word
is both an ordinary noun and a system name, the sentence decides: about the
mechanism this repository runs now or the docs specify to run, the source form
stays; about the thing in the world, the word is translated. Backticks are not
evidence, and nothing here
turns on formatting: the English typesets inconsistently (`docs/10-roadmap.md`
writes heartbeat and housekeeping as bare prose words while
`housekeeping.tick_s` is a real setting key), so a formatting test would send a
translator off to rename a setting. Wording that only *describes* is prose even
when the English happened to leave it in English: `console entry points` and
`Control plane` say what something is instead of naming one of the things
above, so they are translated, and the names inside such wording — the entry
point's `kabanai`, the milestone label `M4` — are what stay. The other
direction is a defect as well: ordinary prose that keeps a source-language word
where the source had an ordinary noun has not said what the source says. Both
halves were settled by the board owner on 2026-10-29 and are written here so
the next translator does not re-litigate them — and neither fix is ever an
opinion of whoever last moved the English: it is a `docs-ru-sync` card's work,
and the drift machinery never opens one — it answers `synced`, `drift` or
`unrowed` for every mirrored original, exits 0 on drift, and prints the one
`card add` line that would open it, which a commit hook, a CI job or a
human runs. That same owner decision is why this paragraph stops at the
test: it says nothing about the register of the mirrors already written, and
reopening that is the owner's call.

The signal lives in the repository, because the board cannot see the repository
(it holds no repos and runs no git, 07-git-integration). `docs/ru/TRANSLATION.md`
lists every English original the Russian directory mirrors, with the SHA-256 of
the bytes that were translated and the date. A row that stops matching means "a
`docs-ru-sync` card is owed" — never "translate it yourself". Do not edit that
manifest to make a check quiet; it belongs to translation cards and to the drift
machinery that prints the line for them. That machinery has landed, and it is a reader rather
than a gate: `uv run python -m kabanai.tools.doc_drift` reads the manifest and
the English files and answers for every mirrored original `synced`, `drift` or
`unrowed`, then names the originals the manifest lists as **not mirrored, on
purpose**. On drift it prints the one `card add` command that would open the
`docs-ru-sync` card and never runs it: the board holds no repositories and runs
no git (07-git-integration), so filing that card stays repository-side wiring —
a commit hook, a CI job or a human runs the line the checker printed.

Schema parity belongs to that reader as well: it compares the fenced `sql` blocks
of a mirrored pair **by name** — the columns and indexes each side declares — and
reports a pair that `differs` with the names only one side carries.
`tests/test_migrations.py` no longer asserts that parity (it keeps the migration
contract and imports the checker's own extraction), so a developer's suite cannot
go red over a file its author is forbidden to edit. A card that changes the
`docs/03` DDL may therefore be started: the gate exists, it reports instead of
failing, and such a card whose mirror lags ends with three clean gates plus an
owed `docs-ru-sync` card. Never delete a parity check or weaken one to get a
green run, and never translate a mirror to hush one.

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
read, no write, no partial validation. Do not build half of a declared feature
so that its tool can answer something cleverer.

## What the server must never do

No git subprocesses, no repository clones, no git-host credentials, no model
calls, no translations in the server process. Git state arrives as **reports**
(`report_branch_state`), and the board's `done` gate reads that ledger.
Transcripts are files with pointers, never blobs in the database.

## SQLite is not forgiving

The MVP store is SQLite; **the deployment store is PostgreSQL** (`docs/09`
Stack). So everything below is a fact about the store you are testing against,
not about the contract: keep the driver's mechanics inside `core/db`, and answer a
driver-level condition (a write lock it will not hand over) with a **named code**
carrying the caller-usable fact, never with a traceback and never with a silent
retry. A caller-facing behavior that leans on a driver default is a bug the
Postgres migration will find before a reviewer does.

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
them in. Splitting, review machinery, merge grants, the runner wrapper,
translation and devops execution landed in M2–M5 (docs/10); what the roadmap
still calls a later or unbuilt candidate stays declared and refused, never
half-built. If the doc is ambiguous, choose the narrower reading, implement it,
and write the ambiguity into a card comment or `docs/10` open question — do not
implement both readings.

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
- Commit only when the card's acceptance criteria are met, and report the branch
  state honestly: `pushed` only after a real push to a remote; a branch handed
  back for review is reported `open` at its actual head; `merged` only after the
  ancestor check above. With no remote a merge is a local fast-forward — never
  report `pushed` when nothing was pushed.

## Report state honestly

`complete_attempt(outcome=success)` requires the card's `verification` commands
to have actually been run, with their results. A session that is out of time,
out of context, or stuck files `post_debrief` with the real failure class before
it ends — the next attempt is cheaper because this one told the truth. Never
close another actor's attempt; `NOT_LEASE_HOLDER` is correct there. If the card
cannot be finished, say which class it is (`spec_unclear`, `env`, `test_fail`,
`timeout`, `other`) and what you tried; that routing is how the board escalates
instead of retrying the same mistake.
