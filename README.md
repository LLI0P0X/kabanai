# kabanai

A kanban board where AI agents are the primary workers and humans are the
escalation layer.

One session = one attempt at a task. On failure, the session writes a
structured debrief into the card before it dies. Context is never carried
between attempts, which keeps token spend flat regardless of how many times a
task has been attempted.

## Core ideas

- **Cards are specs, not stories.** Acceptance criteria and verification
  commands are machine-checkable; reviews are done against them, not vibes.
- **One session = one attempt.** Fresh context every time; failure knowledge
  is persisted as a compact structured debrief, full transcripts live outside
  the card and are fetched on demand only.
- **Agents have levels.** A card declares `min_level`; each stage has a
  default minimum level. Refinement and review require a higher level than
  execution by default. Humans are just actors who can hold leases too.
- **Automation with hard escalation.** Attempt budgets, failure
  classification and risk flags route work to higher levels or to humans
  automatically.
- **Multi-project, multi-user from day one.** Every row hangs off a project
  and every action is attributed to an actor (human or agent), even while the
  auth UI does not exist yet.
- **Git is the work interface.** Branch ↔ card mapping, branch-per-card
  created at refinement, short-lived branches, stacked branches for
  discovered blockers. All git is executed on the agent's local machine —
  by the agent's own terminal in the MVP, by the runner wrapper later; the
  board keeps only the ledger of *reported* state.
- **The server computes nothing heavy.** No git, no model calls, no
  translations in the server process — translation (and future CI,
  embeddings) runs as external stateless services that claim jobs over
  REST, same lease machinery as cards.

## MVP scope — start lean

The first version ships **without the runner wrapper, without translation
and without devops execution**: a human starts a Claude Code session; the
agent does its own git through the terminal and self-reports; lease expiry
is the closure backstop. The docs still describe the full target machinery
precisely because the schema, contracts and stage rules must not need
rework when the enforcement pieces arrive.

## Documentation

| Doc | Contents |
|---|---|
| [task.md](task.md) | Build brief for the implementing agent: reading order, hard constraints, M0+M1 scope, verification |
| [CLAUDE.md](CLAUDE.md) | Standing working rules for any agent editing this repo — read it before touching code or docs |
| [docs/01-overview.md](docs/01-overview.md) | Goals, non-goals, components, terminology |
| [docs/02-lifecycle.md](docs/02-lifecycle.md) | Stages, state machine, failure routing, escalation |
| [docs/03-data-model.md](docs/03-data-model.md) | SQLite schema, DDL, indexes, reserved-for-future parts |
| [docs/04-card-spec.md](docs/04-card-spec.md) | Card fields, debrief schema, i18n rules, token budgets |
| [docs/05-agents.md](docs/05-agents.md) | Levels, task pickup, leases, attempt budgets, runner duties |
| [docs/06-mcp-api.md](docs/06-mcp-api.md) | MCP tool reference used by agents |
| [docs/07-git-integration.md](docs/07-git-integration.md) | Branch policy, merges, commit conventions, devops tasks |
| [docs/08-web-ui.md](docs/08-web-ui.md) | Web interface pages and features |
| [docs/09-architecture.md](docs/09-architecture.md) | Stack (FastAPI + React/TS), modular monolith → microservices, config & budgets, worker, deployment |
| [docs/10-roadmap.md](docs/10-roadmap.md) | Milestones M0–M5 with acceptance criteria |
| [docs/m0-cli-drive-through.md](docs/m0-cli-drive-through.md) | **Record, not a spec:** the M0 acceptance run — the commands that ran and what the board printed, including one card closed on a branch that never merged |
| [docs/mcp-sdk-2.3.0-recipe.md](docs/mcp-sdk-2.3.0-recipe.md) | **Record, not a spec:** what the MCP Python SDK 2.x actually does — door, mount, lifespan, token verifier |

Russian translations of the whole set live in [docs/ru/](docs/ru/) — same
numbering, plus a glossary (RU ↔ code names) in
[docs/ru/README.md](docs/ru/README.md). English originals stay the wording
authority, and the mirrors are re-synced from them by the maintainer — or by a
session explicitly tasked with translating. An implementing agent neither reads
nor edits `docs/ru/` ([CLAUDE.md](CLAUDE.md)).

## Status

Partly built. M0 — schema, service layer, CLI, REST transports — is merged, and
its acceptance run is logged in
[docs/m0-cli-drive-through.md](docs/m0-cli-drive-through.md). M1 (the agent loop
over MCP) is being worked on this board's own cards: the bearer check, the tool
set, payload caps, lease expiry, the claim-race fix and the declared-not-built
boundaries have landed. The door is served too, and you can read that off the
tree instead of trusting this sentence: `backend/kabanai/main.py` imports `Door`
from `.mcp`, and `create_app()` appends `_DoorRoute(door.app, door.paths)` as the
parent router's last route, with `tests/test_mcp_door.py` holding the behavior.
`uv run pytest -q` is what measures the tree; ruff and pyright run clean. No web
UI, no runner wrapper, no translation service.

The docs are still the source of truth for intended behavior; where code and
docs disagree, docs win until they are deliberately amended — and the kinds of
amendment an agent may make are enumerated in [CLAUDE.md](CLAUDE.md). The next
build pass is specced for handoff in [task.md](task.md).
