# M0 CLI drive-through (dogfood log)

Record of the run that satisfies docs/10 M0 **Done when**: one card pushed
through all 7 stages with the CLI alone, events recorded at every move, the
branch state written to the ledger by hand, and a second project plus a second
human added without touching the schema. Everything below is what actually ran
against `data/kabanai.sqlite` on 2026-10-28, with the output the board printed.
A `…` inside quotes marks reason prose left out to keep the log readable; no
flag, id, stage or output value was altered.
This note is deliberately unnumbered so it does not read as part of the 01–10
series.

## The board: two projects, two humans, two agents

```console
$ uv run kabanai project add kabanai --prefix KBN --owner lliopox
{"id": "01M5ZZZNXCDQCX0NAQDVCG4773", "name": "kabanai", "prefix": "KBN"}
$ uv run kabanai human add maint --project kabanai --role maintainer
{"actor": "01M5ZZZP4HX2S09ZT4485J1TFJ", "role": "maintainer"}
$ uv run kabanai agent add kaban-l1 --project kabanai --level 1 --driver claude-code
{"actor": "01M5ZZZPBNDB21HW37HR7QFEAX", "level": 1, "driver": "claude-code"}
$ uv run kabanai agent add kaban-l2 --project kabanai --level 2 --driver claude-code
{"actor": "01M5ZZZPJRTZTTC4HCQD11H8HH", "level": 2, "driver": "claude-code"}
$ uv run kabanai token issue --project kabanai --actor kaban-l1
{"token": "…", "id": "01M5ZZZPSTKEEYDX396PB8WT6J",
 "scopes": ["project:01M5ZZZNXCDQCX0NAQDVCG4773"]}
```

The raw token is printed once and stored hashed; it is not written here.

A second project with its own workspace, owner and member — the schema is the
same file, no migration, no new column:

```console
$ uv run kabanai project add pets-docs --prefix PKB --owner doc-maint --workspace pets
{"id": "01M600551KJCJN2QFMEH9WAKEQ", "name": "pets-docs", "prefix": "PKB"}
$ uv run kabanai human add reader --project pets-docs --role member
{"actor": "01M600558R19H64X7EAQBSXVYP", "role": "member"}
$ uv run kabanai card add --project pets-docs --actor doc-maint --title "Write the CLI cheat sheet" --min-level 1
{"key": "PKB-1", "stage": "backlog", "min_level": 1}
```

## The work of this pass, filed as cards

The board holds its own remaining work, so the milestone is described by cards
rather than by prose:

| Key | Title | min_level |
|---|---|---|
| KBN-1 | MCP door: mount MCPServer into the app and answer over /mcp | 2 |
| KBN-2 | Bearer to actor: token_verifier reuses actors.authenticate | 1 |
| KBN-3 | Loop tools: the 16 MCP calls an agent needs at M1 | 1 |
| KBN-4 | Lease expiry: a dead lease auto-debriefs timeout and frees the card | 2 |
| KBN-5 | Claim race: two claimants on one ready card leave one winner | 2 |
| KBN-6 | Payload caps: an over-cap write answers BUDGET, never truncates | 1 |
| KBN-7 | Declared boundaries: four tools answer NOT_IMPLEMENTED until M2 | 1 |
| KBN-9 | Commit the M0 layer: app, routers, tests and the doc amendments | 1 |
| KBN-10 | Build M1: the MCP door and the five loop behaviors | 2 |

KBN-9 landed as commit `kaban(KBN-9): M0 layer — app assembly, REST
transports, docs-as-schema tests` on branch
`kaban/KBN-9-commit-m0-layer`. KBN-9 was walked to `done` through the same verbs
the same day — its branch really merged, and `uv run pytest -q` was reported ok
from a run that really passed.

M1 has since started, driven on the board's own cards. KBN-2, KBN-3, KBN-4,
KBN-6 and KBN-7 are `done`, and each reported sha is a commit in `main`'s
history. KBN-5 (the claim race) is the card being worked now; KBN-10 (M1 as a
whole) is still `backlog`.

KBN-1 is the counterexample, and this note keeps it visible instead of quieting
it. The board has KBN-1 at `done` with a `card_branches` row saying `merged` at
`d94f34d`, but `git merge-base --is-ancestor d94f34d main` answers *no*: that
commit lives only on `kaban/KBN-1-mount-mcp-door`, and `main`'s `main.py` still
mounts no MCP door. No code lied — the `done` gate reads the ledger, and the
ledger reads what the session reported (07-mvp). A card closed on a branch that
never landed is precisely what the MVP trust model costs while there is no
wrapper and no git-host receive hook; the branch-staleness badge (08-board) is
the UI half of the same fact. The repair is not a doc edit: land the branch, or
move the card back and re-report the state.

## KBN-8 through the seven stages

KBN-8 — "Drive one card through all 7 stages using the CLI only" — is the card
this note exists for. A human (owner `lliopox`) did every move; `maint`
reviewed, because a reviewer may not be the actor that produced the attempt.

```console
$ uv run kabanai card move KBN-8 --to refinement --actor lliopox --reason "shaped the spec: acceptance ids and the branch name are settled"
{"key": "KBN-8", "stage": "refinement"}
$ uv run kabanai card move KBN-8 --to ready --actor lliopox --reason "acceptance criteria and a verification command are present; min_level 1"
{"key": "KBN-8", "stage": "ready"}
$ uv run kabanai attempt claim KBN-8 --actor lliopox
{"key": "KBN-8", "attempt": "01M6005YBF5X9BEF8791RH5BNH", "stage": "in_progress",
 "lease_expires_at": "2026-11-04T00:57:21.007980+00:00"}
$ uv run kabanai attempt heartbeat --project kabanai --actor lliopox
{"attempt": "01M6005YBF5X9BEF8791RH5BNH", "heartbeat_at": "2026-10-28T00:58:21.977443+00:00"}
$ uv run kabanai branch link KBN-8 kaban/KBN-8-cli-drive-through --base main --actor lliopox
{"branch": "kaban/KBN-8-cli-drive-through", "base": "main", "status": "open"}
$ uv run kabanai branch report KBN-8 kaban/KBN-8-cli-drive-through open --actor lliopox
{"branch": "kaban/KBN-8-cli-drive-through", "status": "open", "head_sha": null}
```

Then the attempt closed and the review gate opened:

```console
$ uv run kabanai attempt complete 01M6005YBF5X9BEF8791RH5BNH --outcome success \
    --verification 'uv run kabanai card show KBN-8|true|exit 0 at close time; ...'
{"attempt": "01M6005YBF5X9BEF8791RH5BNH", "status": "completed", "outcome": "success"}
$ uv run kabanai card move KBN-8 --to review_queue --actor lliopox --reason "attempt closed success with the declared verification reported"
{"key": "KBN-8", "stage": "review_queue"}
$ uv run kabanai card move KBN-8 --to in_review --actor maint --reason "review requested from the maintainer; ..."
{"key": "KBN-8", "stage": "in_review"}
```

The last two commands are what this note and its branch are for: the branch got
merged locally and the state was reported to the ledger by hand
(`branch report … merged <sha>`), after which

```console
$ uv run kabanai card move KBN-8 --to done --actor maint --reason "…"
{"key": "KBN-8", "stage": "done"}
```

satisfies the docs/02 gate that a card cannot be `done` unless the ledger
records a merged branch for it.

## KBN-9 walked the same way

The card for the layer itself got its own walk, so the board says the same thing
the git history says. Same seven verbs, `maint` reviewing again:

```console
$ uv run kabanai card move KBN-9 --to refinement --actor lliopox --reason "…"
$ uv run kabanai card move KBN-9 --to ready --actor lliopox --reason "…"
$ uv run kabanai attempt claim KBN-9 --actor lliopox
{"key": "KBN-9", "attempt": "01M600MA89AV2QKX37SG89ZH3R", "stage": "in_progress",
 "lease_expires_at": "2026-11-04T01:05:11.945032+00:00"}
$ uv run kabanai branch link KBN-9 kaban/KBN-9-commit-m0-layer --base main --actor lliopox
{"branch": "kaban/KBN-9-commit-m0-layer", "base": "main", "status": "open"}
$ uv run pytest -q
32 passed in 1.36s
$ uv run kabanai attempt complete 01M600MA89AV2QKX37SG89ZH3R --outcome success \
    --verification 'uv run pytest -q|true|32 passed, no skips and no failures'
{"attempt": "01M600MA89AV2QKX37SG89ZH3R", "status": "completed", "outcome": "success"}
$ uv run kabanai card move KBN-9 --to review_queue --actor lliopox --reason "…"
{"key": "KBN-9", "stage": "review_queue"}
$ uv run kabanai card move KBN-9 --to in_review --actor maint --reason "…"
{"key": "KBN-9", "stage": "in_review"}
$ uv run kabanai branch report KBN-9 kaban/KBN-9-commit-m0-layer merged --actor lliopox \
    f78532450a14346e6ccf4d5df309e0d1dcd6eae7
{"branch": "kaban/KBN-9-commit-m0-layer", "status": "merged",
 "head_sha": "f78532450a14346e6ccf4d5df309e0d1dcd6eae7"}
$ uv run kabanai card move KBN-9 --to done --actor maint --reason "…"
{"key": "KBN-9", "stage": "done"}
```

## Refusals the drive proves are real

Each of these was hit while driving the board and is the services' own code,
rendered once by the app:

- `card move KBN-8 --to in_progress` by hand → `NOT_LEASE_HOLDER` — the claim
  path owns that entry, a bare `move_stage` cannot cut in.
- `card move KBN-8 --to in_review --actor lliopox` → `ILLEGAL_MOVE`,
  "a reviewer may not be the actor that produced the attempt".
- `project add` reusing prefix `KBN` → `CONFLICT`.
- `branch link KBN-1 feature/KBN-1-any` → `ILLEGAL_MOVE`, the branch must live
  under `git.branch_prefix`.

## What the ledger ended up carrying

- `cards`: KBN-8 and KBN-9 `done` (both walked through the seven stages, each
  with its own branch report); KBN-1..KBN-7 and KBN-10 `backlog`; PKB-1 `backlog`.
- `card_branches`: `kaban/KBN-8-cli-drive-through` and
  `kaban/KBN-9-commit-m0-layer`, both base `main`, both status
  `merged`, each `head_sha` reported by hand. This repo has no remote, so
  `pushed` was never claimed — the ledger goes `open` → `merged` and says so.
- `attempts`: two rows, both `status completed`, both `outcome success`, each
  carrying the verification command it declared reported ok with an `output_ref`
  that states what actually printed at close time (`stage: in_progress` for
  KBN-8; the `done` gate is the merged branch row, not that command's output).
  verification command reported ok with an `output_ref` that states what it
  actually printed at close time (`stage: in_progress`; the `done` gate is the
  merged branch row, not that command's output).
- `events`: one row per mutation — `card.moved` per stage, `attempt.started`,
  `lease.touched` for the heartbeat, `branch.linked`/`branch.reported`,
  `attempt.completed`, plus the actor/member rows from seeding the board.

`uv run kabanai events show --card KBN-8` replays the whole card, which is what
the acceptance criterion `seven-stages` verifies.
