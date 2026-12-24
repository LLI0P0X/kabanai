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
  and every action is attributed to an actor (human or agent).
- **Git is the work interface.** Branch ↔ card mapping, branch-per-card,
  short-lived branches. All git is executed on the agent's local machine; the
  board keeps only the ledger of *reported* state.
- **The server computes nothing heavy.** No git, no model calls, no
  translations in the server process — translation and future CI run as
  external stateless services that claim jobs over REST, same lease machinery
  as cards.

## Repository layout

| Path | What lives there |
|---|---|
| `backend/kabanai/` | the server: FastAPI modular monolith, service layer, the `kabanai` CLI, the MCP door |
| `frontend/` | the web UI — React + TypeScript, built with vite |
| `services/kabanai_translation/` | the external translation service; claims translation jobs over REST |
| `worker/kabanai_worker/` | the runner wrapper that drives a coding session against the board |
| `deploy/` | deployment artifacts: the devops permission allowlist, the translation service, a receive hook |
| `docs/` | the specification — English is the wording authority |
| `tests/` | the proof: the pytest suite, migrations, and door behavior |

## Quickstart

Everything below runs from the repository root; `uv` resolves the virtualenv
that spans `backend/`, `services/` and `worker/`.

```console
# 1. install dependencies
uv sync

# 2. create a board file and bring its schema up to date
export KABANAI_DB=data/kabanai.sqlite   # the CLI default; point it elsewhere for a scratch board
uv run alembic upgrade head

# 3. bootstrap: a project with an owner, an agent, and a token for that agent
uv run kabanai project add myproject --prefix MY --owner alice --lang en
uv run kabanai agent add my-agent --project myproject --level 1
uv run kabanai token issue --project myproject --actor my-agent   # raw token is shown once
uv run kabanai card add --project myproject --actor alice \
  --title "first card" --description "what done looks like"

# 4. start the server — the MCP door and REST answer here
uv run uvicorn kabanai.main:app --host 127.0.0.1 --port 8765

# 5. the web UI (the server also serves built assets from serving.static_dir)
npm --prefix frontend install
npm --prefix frontend run dev
```

The CLI is `KABANAI_DB=<board> uv run kabanai <group> <verb>` — groups are
`project`, `human`, `agent`, `token`, `card`, `attempt`, `branch`, `events`,
`backup`. `kabanai --help` and `kabanai <group> <verb> --help` are the
reference; [docs/06](docs/06-mcp-api.md) names every tool and its refusals.

> **Never point a migration at the live board** (`data/kabanai.sqlite`). Tests
> build their own file; inspect the live board read-only
> (`sqlite3.connect("file:…?mode=ro", uri=True)`).

## Connecting a client (agent or service)

A client of the board never gets direct database access — it sees only named
verbs, at one of two doors that share a single service layer:

- **MCP door** — `POST /mcp` (streamable HTTP). This is how an agent's tool
  calls arrive.
- **REST** — one router per module; the web UI and external services read and
  write here.

Both authenticate the same way: `Authorization: Bearer <api token>`, mapped to
an actor with project scopes. To hand a new agent the board:

1. **Give it an identity.** `kabanai agent add <name> --project <p> --level <n>`
   registers an actor; every write is attributed to it. Levels and roles are
   checked server-side per call — an agent's claim of being L2 is never trusted.
2. **Issue it a token.** `kabanai token issue --project <p> --actor <name>`
   prints the raw token **once** (only its sha256 is stored). `--project`
   already carries the `project:<id>` scope that unlocks board tools; add
   `--scope jobs:<kind>` (e.g. `jobs:translate`) for a job service.
3. **Point it at the door.** An MCP client config looks like:

   ```json
   {
     "mcpServers": {
       "kabanai": {
         "type": "http",
         "url": "http://127.0.0.1:8765/mcp",
         "headers": { "Authorization": "Bearer <token>" }
       }
     }
   }
   ```

The MCP door is **bearer-only**: a human session cookie never authenticates a
tool call. The contract an agent works against is
[docs/06](docs/06-mcp-api.md) (its tools and named refusals),
[docs/02](docs/02-lifecycle.md) (stages and routing) and
[docs/05](docs/05-agents.md) (levels and roles).

An agent that shares this repository's checkout can instead drive the CLI
directly (`KABANAI_DB=<board> uv run kabanai …`), which opens the board file
and presents an `--actor`; no token is involved on that local path.

## Working a card

One session claims one card and owns one lease until it closes. The loop:

**claim** (`ready` → `in_progress`) → branch `kaban/<KEY>-<slug>` and register
it → do the work → run the quality gates → **complete the attempt** (the
card's `verification` commands must actually have run) → move to
`review_queue` → a *different* actor reviews → merge → report the branch
`merged` → `done`.

A reviewer may not be the producer, and a human reviewer must be an owner or
maintainer. The board's `done` gate reads the ledger of *reported* branch
state — it never runs git itself.
[docs/02](docs/02-lifecycle.md) and
[docs/07](docs/07-git-integration.md) carry the full rules.

## Quality gates

Before closing a card, all of these clean (the frontend build too for UI work):

```console
uv run ruff check .
uv run pytest -q
uv run pyright
npm --prefix frontend run build
```

Never weaken, skip or rewrite an assertion to make it pass — report it instead.
The full working rules are in [CLAUDE.md](CLAUDE.md).

## Documentation

| Doc | Contents |
|---|---|
| [task.md](task.md) | Build brief for the implementing agent: reading order, hard constraints, verification |
| [CLAUDE.md](CLAUDE.md) | Standing working rules for any agent editing this repo — read it before touching code or docs |
| [docs/01-overview.md](docs/01-overview.md) | Goals, non-goals, components, terminology |
| [docs/02-lifecycle.md](docs/02-lifecycle.md) | Stages, state machine, failure routing, escalation |
| [docs/03-data-model.md](docs/03-data-model.md) | SQLite schema, DDL, indexes, reserved-for-future parts |
| [docs/04-card-spec.md](docs/04-card-spec.md) | Card fields, debrief schema, i18n rules, token budgets |
| [docs/05-agents.md](docs/05-agents.md) | Levels, task pickup, leases, attempt budgets, runner duties |
| [docs/06-mcp-api.md](docs/06-mcp-api.md) | MCP tool reference and REST surface used by agents |
| [docs/07-git-integration.md](docs/07-git-integration.md) | Branch policy, merges, commit conventions, devops tasks |
| [docs/08-web-ui.md](docs/08-web-ui.md) | Web interface pages and features |
| [docs/09-architecture.md](docs/09-architecture.md) | Stack, modular monolith, config & budgets, deployment, security |
| [docs/10-roadmap.md](docs/10-roadmap.md) | Milestones M0–M5 with acceptance criteria |
| [docs/m0-cli-drive-through.md](docs/m0-cli-drive-through.md) | **Record, not a spec:** the M0 acceptance run |
| [docs/mcp-sdk-2.3.0-recipe.md](docs/mcp-sdk-2.3.0-recipe.md) | **Record, not a spec:** what the MCP Python SDK 2.x does |

Russian translations of the whole set live in [docs/ru/](docs/ru/) — same
numbering, plus a glossary. English originals stay the wording authority; an
implementing agent neither reads nor edits `docs/ru/` ([CLAUDE.md](CLAUDE.md)).

## Status

M0–M5 are merged on this tree: the schema and service layer, the agent loop
over MCP, refinement/review/branching, the human web UI, the control plane
(skills and the agent registry), and the M5 trio — the external translation
service, the devops execution contract, and human login sessions. The runner
wrapper lives under `worker/`, the external services under `services/` and
`deploy/`. [docs/10-roadmap.md](docs/10-roadmap.md) carries each milestone's
acceptance criteria; `uv run pytest -q` is what measures the tree.

## License

kabanai is source-available under a [proprietary EULA](EULA.txt).
Commercial and noncommercial use are currently free for everyone.
No account, activation or financial reporting is required.

You may build and modify the tool internally. You keep your work and
can sell or share it without royalties. Redistribution of the tool
itself is restricted. GitHub's platform permissions remain in effect.

A [complete licensing notice](LICENSING.md) starts a transition of at
least six calendar months before revenue thresholds can apply, including
to older releases under this EULA and self-built copies. Noncommercial
use stays free. See the EULA for details and exceptions.

Copyright © 2026 LLI0P0X · Contact 75387978+LLI0P0X@users.noreply.github.com
