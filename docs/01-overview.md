# 01. Overview

## What this is

kabanai is a kanban board + task server designed so that AI agents can pick up,
execute, and review work autonomously across multiple repositories and projects,
with humans participating as first-class actors for refinement, review and
escalated tasks.

## Goals

1. **Token economy.** The unit of work execution is a single fresh agent
   session. It receives a compact card (spec + pointers), not accumulated
   history. Failed attempts leave a structured debrief on the card; full
   transcripts are stored outside the board and referenced, never inlined.
2. **Full automation by default.** Agents pick tasks by level and priority,
   execute, self-report outcomes, request review. Nothing waits for a human
   unless an escalation rule fires.
3. **Human handoff that is not a special case.** Humans claim cards with the
   same lease mechanism as agents. "Needs human" is a flag on a card, not a
   separate system.
4. **Multi-project, multi-user.** Several projects (repos) and several humans
   share one server. Permissions, roles and per-project settings exist in the
   schema from the beginning even while the interactive auth UI is postponed.
5. **Ops work is normal work.** Devops tasks (server setup, deploys, cron)
   flow through the same board with the same stages, executed by agents that
   run on servers instead of developer machines.

## Non-goals (for now)

- CI/CD system of its own. kabanai *records* verification results and gates
  stages on them; running full CI pipelines is delegated to the repo's own CI
  or to the executing agent, with a native CI job-consumer as a post-M5
  candidate (10-candidates).
- IDE/editor integration.
- Mobile UI.
- SaaS multi-tenancy hardening (billing, org isolation guarantees). A
  `workspaces` layer exists to make this possible later, nothing more.

## Components

```
   web UI ────────► ┌───────────────────────────────┐
   (humans)         │         board server          │  no git, no model
   translation ───► │   REST + MCP + SSE + SQLite   │  calls in this
   svc (job poll)   └──────▲────────────────▲───────┘  process
                           │ MCP/HTTPS      │ REST (job claim/result)
                ┌──────────┴─────────┐  ┌───┴───────────────┐
                │ worker runner      │  │ translation svc   │ stateless,
                │ (lives on agent    │  │                   │ N replicas
                │  machines; owns    │  └───────────────────┘
                │  ALL git)          │
                │ clone·worktree·    │────► git host (SSH)
                │ push·merge·report  │
                └───────┬────────────┘
                        │ driver shim
                ┌───────▼────────────┐
                │ claude -p (or      │  one process per attempt,
                │ analog), headless  │  fresh context, MCP token in env
                └────────────────────┘
```

- **Board server** — one FastAPI app (Python): REST API (web UI), MCP
  server (agents), SSE event stream, SQLite; modular monolith with an
  explicit microservice split path (09).
- **Worker runner** — daemon (`kabanai-worker`) on the agent's local
  machine: starts sessions, owns git orchestration (clone cache, worktrees,
  push, merge execution), guarantees attempt closure. **Target shape, not
  MVP** — the MVP runs runner-less: a human launches Claude Code in their
  own checkout, the agent drives git itself, lease expiry is the backstop
  (05-mvp, 07-mvp).
- **Translation service** — separate stateless process claiming jobs over
  REST (the pattern for all future heavy side work). Queue table and
  contract reserved from M0; built only when i18n is actually needed.
- **Web UI** — board for humans: cards, attempts, agents, skills, settings.
- **Git integration** — the server keeps a branch↔card ledger fed by
  *reported* state; git itself runs where the agent runs (the agent's own
  terminal in the MVP, wrapper-managed worktrees later); merging follows
  dependency order.

## Terminology

| Term | Meaning |
|---|---|
| workspace | Top-level container; today exactly one, added so multi-tenancy later needs no migration |
| project | A repo / product with its own board, settings, members |
| card / task | A unit of work with stages, spec, acceptance criteria |
| actor | Human or agent; everything that acts has an actor id |
| agent | A configured executor: level, model, skills, domains |
| attempt | One leased session of one actor on one card |
| lease | Time-limited exclusive right to work on a card |
| debrief | Structured end-of-attempt report (success or failure) |
| canonical fields | English title/description — the single source of truth |
