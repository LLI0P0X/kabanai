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

Russian translations of the whole set live in [docs/ru/](docs/ru/) — same
numbering, plus a glossary (RU ↔ code names) in
[docs/ru/README.md](docs/ru/README.md). English originals stay the wording
authority: when a translation drifts, both files get fixed.

## Status

Design phase. No code yet. The docs are the source of truth for intended
behavior; where code and docs disagree, docs win until they are deliberately
amended. The first build pass (M0 + M1, runner-less) is specced for handoff in
[task.md](task.md).
