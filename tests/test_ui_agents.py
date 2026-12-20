"""KBN-86's proof shape: the Agents page's two reads and the no-action rule.

The card's three acceptance items, and what proves each here (the filing's
pictures 1-9 are the measurements this file starts from; no JS test framework
is invented — the card says so, and the recorded build/typecheck carry the
forms):

* **registry-lists** — the registry renders docs/08's fields from the real
  columns (status, level per project with the override, model, last seen, live
  lease) through the read-side extension of the actors router. The data leg
  walks agents over a real board (CLI `agent add`), claims one so its status
  and lease are live, and reads `GET /projects/{ref}/agents`; the override leg
  seeds `project_members.level` the way no verb writes it (the
  `test_ui_live_board._seed_i18n` precedent) and proves `level_of`'s override
  reaches the row; the route leg pins the page's reference against the
  backend's own OpenAPI table (the KBN-85 picture).
* **stats-compute** — the per-agent stats compute the four facts docs/08
  names: attempts completed/failed, the failure-class histogram, tokens +
  cost from `attempts.usage`, and the divergence count docs/07's gate
  surfaces. The data leg walks an agent through claim/complete/debrief and a
  fail `record_review` over the MCP door (the `_mcp` precedent — record_review's
  door is the MCP one), and reads `GET /projects/{ref}/agents/{actor_id}/stats`.
  The divergence derivation is the card's one narrow recorded reading (filing
  picture 5): fail verdicts against the agent's own produced attempts, the
  `failures_at_level` attribution shape keyed by actor. The damaged-column leg
  proves the recorded usage scan: one row whose `usage` will not parse refuses
  the whole read `MALFORMED_COLUMN`, never a partial sum.
* **the-page-renders-no-m4-action** — the page renders no action the milestone
  does not name. Pause and token rotation are M4 (docs/10) and the deferral is
  recorded in a card comment; what pytest carries is the provable half — every
  fetch the page and its read module make is a GET, the page holds no door of
  its own, and no write verb rides the agents' reads.

The recorded readings the legs below rest on (each named in a card comment):

* **route shape** — the registry is `GET /projects/{ref}/agents` on the actors
  router and the stats `GET /projects/{ref}/agents/{actor_id}/stats` on the
  attempts router: project-scoped like their REST siblings (the KBN-83/85
  precedent), each on the router of the module that owns the table it reads.
* **registry row set** — the project's agent members; the registry lists
  agents, not humans (filing picture 9). The row carries docs/08's five fields
  plus the identity the stats route addresses (`actor_id`) and the page says
  the agent by (`name`).
* **lease column** — `attempts.repo.live_for` per agent (filing picture 3),
  the list shape whoami's `leases[]` answers, empty when the agent holds none.
* **completed/failed** — the row's `status` column (`completed`/`failed` are
  two of the five values docs/03-notes lists); the budget's counted set is
  docs/02's rule, not this page's field.
* **usage scan** — the stats read **is** a scan in the docs/06 sense (filing
  picture 4): one consult of `usage` per row, one `MALFORMED_COLUMN` refusal
  naming every damaged row, never a partial sum.
* **divergence** — fail `review.done` verdicts whose reviewed attempt the
  agent produced (filing picture 5's precedent, keyed by actor).
* **navigation** — the third client-side view on the KBN-85 recorded shape
  (filing picture 6): the URL never changes, so the no-fallback mount is never
  exercised by this page.
"""

import asyncio
import json
import re
from pathlib import Path

import httpx2
from fastapi.testclient import TestClient
from kabanai.core.db import readonly, transaction
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from kabanai.modules.actors.models import AGENT_STATUSES, PROJECT_MEMBERS
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.models import ATTEMPTS
from kabanai.modules.projects.service import project_id
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import update

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_ui_actions.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


# ---------------------------------------------------------------------------
# The board's verbs from a test, and the MCP wire (the KBN-83/85 helpers)
# ---------------------------------------------------------------------------


def _card(call, title: str) -> str:
    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _move(call, key: str, to: str, actor: str = "llipox") -> None:
    code, _body, err = call(
        ["card", "move", key, "--to", to, "--actor", actor, "--reason", f"walk-in: {key}"]
    )
    assert code == 0, f"the board refused the move into {to}: {err}"


def _to_ready(call, key: str) -> None:
    _move(call, key, "refinement")
    _move(call, key, "ready")


def _agent(call, name: str, level: int = 1, model: str | None = None) -> None:
    argv = ["agent", "add", name, "--project", "kaban", "--level", str(level)]
    if model is not None:
        argv += ["--model", model]
    code, _body, err = call(argv)
    assert code == 0, f"the board refused the agent: {err}"


def _claim(call, key: str, actor: str) -> str:
    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim of {key} by {actor}: {err}"
    return str(body["attempt"])


def _actor_id(name: str) -> str:
    async def find() -> str:
        async with readonly() as conn:
            who = await actor_of(conn, name)
        return who.id

    return asyncio.run(find())


def _mcp(token: str, tool: str, arguments: dict) -> dict:
    """One call over the MCP wire, through a door of its own: the body it
    answered (the `tests/test_ui_actions.py` pattern). record_review's door is
    the MCP one (filing picture 9), so the divergence leg wires the fail
    verdict over it."""

    from kabanai.core.config import resolve_system_settings

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers=bearer(token),
    )

    async def run() -> dict:
        async with door.manager.run(), Client(
            streamable_http_client(f"{origin}{door.path}", http_client=http),
            raise_exceptions=True,
        ) as client:
            answer = await client.call_tool(tool, arguments)
        assert (
            answer.structured_content is not None
        ), "a handler answer reaches the client structured"
        return dict(answer.structured_content)

    return asyncio.run(run())


# ---------------------------------------------------------------------------
# registry-lists: the registry over a walked board
# ---------------------------------------------------------------------------


def test_the_registry_lists_the_agents_with_the_fields_docs08_names(played, call) -> None:
    """registry-lists, the data half: the registry renders docs/08's fields
    from the real columns. Over a real board the walk adds two agents and
    claims one (so its status is `working` and its lease live), reads
    `GET /projects/{ref}/agents`, and proves: the agents answer with status,
    level, model, last seen and lease; the claimed agent's status and lease are
    live while the idle agent's are not; and the humans the fixture carries are
    **not** in the registry — it lists agents, not humans (filing picture 9)."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "worker", level=1, model="sonnet")
    _agent(call, "helper", level=2)
    key = _card(call, "the card the registry agent claims")
    _to_ready(call, key)
    _claim(call, key, "worker")

    with served() as client:
        answer = client.get("/projects/kaban/agents", headers=bearer(token))
    assert answer.status_code == 200, answer.text[:200]
    rows = {row["name"]: row for row in answer.json()}

    # The registry lists the agents, not the humans the fixture carries.
    assert {"worker", "helper"} <= set(rows), rows
    assert "llipox" not in rows and "nadia" not in rows, (
        f"the registry lists a human: {sorted(rows)}"
    )

    worker, helper = rows["worker"], rows["helper"]
    # docs/08's five fields, from the real columns, on every row.
    for row in (worker, helper):
        assert {"status", "level", "model", "last_seen_at", "lease"} <= set(row), row
        assert row["status"] in AGENT_STATUSES, row
    # The claimed agent: `working` (claim's write), a live lease, last seen moved.
    assert worker["status"] == "working", worker
    assert worker["last_seen_at"] is not None, worker
    assert len(worker["lease"]) == 1, worker
    assert worker["lease"][0]["card_id"], worker
    assert worker["lease"][0]["lease_expires_at"], worker
    # The idle agent: `idle`, no lease, never seen.
    assert helper["status"] == "idle", helper
    assert helper["lease"] == [], helper
    assert helper["last_seen_at"] is None, helper
    # The level is the agent's, and the model the row carries.
    assert worker["level"] == 1 and helper["level"] == 2, (worker, helper)
    assert worker["model"] == "sonnet" and helper["model"] is None, (worker, helper)
    # The identity the stats route addresses.
    assert worker["actor_id"] == _actor_id("worker"), worker


def test_the_registry_level_carries_the_override(played, call) -> None:
    """registry-lists, the override half: docs/08's "level per project" is the
    effective level — `project_members.level` when set, else `agents.level`
    (docs/05), rendered through `level_of`, the one function that states the
    rule. No verb of this build writes the override (filing picture 1: the
    membership is inserted with `level=None`), so the fixture seeds it the way
    `tests/test_ui_live_board.py` seeds the columns no writer reaches, and the
    registry must answer the override, not the agent's global default."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "overridee", level=1)
    # Resolved outside the coroutine: `_actor_id` owns an `asyncio.run` of its
    # own, and a running loop would refuse the nested one.
    agent = _actor_id("overridee")

    async def seed() -> None:
        async with transaction() as conn:
            scope = await project_id(conn, "kaban")
            await conn.execute(
                update(PROJECT_MEMBERS)
                .where(
                    (PROJECT_MEMBERS.c.project_id == scope)
                    & (PROJECT_MEMBERS.c.actor_id == agent)
                )
                .values(level=3)
            )

    asyncio.run(seed())

    with served() as client:
        found = client.get("/projects/kaban/agents", headers=bearer(token))
    rows = {row["name"]: row for row in found.json()}
    assert rows["overridee"]["level"] == 3, (
        f"the registry rendered the agent's global level, not the override: {rows['overridee']}"
    )


# ---------------------------------------------------------------------------
# stats-compute: the four facts docs/08 names, and the usage scan
# ---------------------------------------------------------------------------

_USAGE = {"input_tokens": 100, "output_tokens": 200, "cost_usd": 0.05, "seconds": 42}


def test_the_stats_answer_the_four_facts_docs08_names(played, call) -> None:
    """stats-compute: the per-agent stats compute the four facts docs/08 names.
    The walk produces, for one agent: one completed attempt carrying usage, one
    debriefed attempt (a failure class), and one completed attempt that a human
    then fails in review over the MCP door — so the completed/failed counts,
    the histogram, the tokens + cost sum and the divergence count all have a
    row behind them. The divergence derivation is the card's one narrow
    recorded reading (filing picture 5): the fail `review.done` verdict whose
    reviewed attempt the agent produced, the `failures_at_level` attribution
    shape keyed by the agent's actor id."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "statworker", level=1)
    actor = _actor_id("statworker")

    # Card A: claim, complete with usage — a completed attempt and the tokens.
    card_a = _card(call, "the card the stats agent completes")
    _to_ready(call, card_a)
    attempt_a = _claim(call, card_a, "statworker")
    code, _body, err = call(
        [
            "attempt", "complete", attempt_a, "--outcome", "success",
            "--usage-json", json.dumps(_USAGE),
        ]
    )
    assert code == 0, f"the board refused the close: {err}"

    # Card B: claim, debrief too_hard — a failed attempt and a failure class.
    card_b = _card(call, "the card the stats agent debriefs")
    _to_ready(call, card_b)
    attempt_b = _claim(call, card_b, "statworker")
    code, _body, err = call(
        ["attempt", "debrief", attempt_b, "--class", "too_hard", "--summary", "stuck"]
    )
    assert code == 0, f"the board refused the debrief: {err}"

    # Card C: claim, complete, then a human fails it in review — a divergence.
    card_c = _card(call, "the card the stats agent gets failed in review")
    _to_ready(call, card_c)
    attempt_c = _claim(call, card_c, "statworker")
    code, _body, err = call(["attempt", "complete", attempt_c, "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"
    _move(call, card_c, "review_queue", actor="statworker")
    _move(call, card_c, "in_review")
    review = _mcp(
        token,
        "record_review",
        {
            "card_key": card_c,
            "attempt_id": attempt_c,
            "items": [{"id": "a1", "pass": False, "note": "the re-run disagreed"}],
            "verdict": "fail",
        },
    )
    assert review == {"key": card_c, "verdict": "fail", "stage": "ready"}, review

    with served() as client:
        answer = client.get(
            f"/projects/kaban/agents/{actor}/stats", headers=bearer(token)
        )
    assert answer.status_code == 200, answer.text[:200]
    stats = answer.json()

    # The four facts docs/08 names, from the rows the walk left.
    assert stats["completed"] == 2, stats  # cards A and C
    assert stats["failed"] == 1, stats  # card B, debriefed
    assert stats["failure_classes"] == {"too_hard": 1}, stats
    assert stats["input_tokens"] == 100 and stats["output_tokens"] == 200, stats
    assert stats["cost_usd"] == 0.05, stats
    # The divergence: the fail review of the agent's own produced attempt.
    assert stats["divergence"] == 1, stats


def test_a_damaged_usage_column_refuses_the_whole_stats_read(played, call) -> None:
    """stats-compute, the scan half (the recorded reading, filing picture 4):
    the stats read **is** a scan in the docs/06 06-conventions sense — it
    consults `usage` once per row, so one row whose stored text will not parse
    refuses the **whole** read `MALFORMED_COLUMN`, never a partial sum. The
    fixture gives the agent one clean attempt carrying tokens and one damaged
    `usage` (seeded past every verb, the `test_attempt_column_refusal` /
    `_seed_i18n` precedent): a partial sum would answer the clean row's 100
    tokens, so the refusal — not a number — is the proof."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _agent(call, "damagedworker", level=1)
    actor = _actor_id("damagedworker")

    # The clean attempt: claim, complete with usage.
    clean = _card(call, "the card with the readable usage")
    _to_ready(call, clean)
    attempt_clean = _claim(call, clean, "damagedworker")
    code, _body, err = call(
        [
            "attempt", "complete", attempt_clean, "--outcome", "success",
            "--usage-json", json.dumps(_USAGE),
        ]
    )
    assert code == 0, f"the board refused the close: {err}"

    # The damaged attempt: claim, complete, then store text that will not parse.
    damaged = _card(call, "the card with the damaged usage")
    _to_ready(call, damaged)
    attempt_damaged = _claim(call, damaged, "damagedworker")
    code, _body, err = call(["attempt", "complete", attempt_damaged, "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"

    async def seed() -> None:
        async with transaction() as conn:
            await conn.execute(
                update(ATTEMPTS).where(ATTEMPTS.c.id == attempt_damaged).values(usage="not json")
            )

    asyncio.run(seed())

    with served() as client:
        answer = client.get(
            f"/projects/kaban/agents/{actor}/stats", headers=bearer(token)
        )
    assert answer.status_code == REFUSAL_STATUS, (
        f"the damaged usage answered a partial sum instead of refusing: "
        f"{answer.status_code} {answer.text[:200]!r}"
    )
    body = answer.json()
    assert body["error"]["code"] == "MALFORMED_COLUMN", body
    details = body["error"]["details"]
    # The scan names every damaged row it read: the card, the column and the
    # attempt whose `usage` will not parse (docs/06 06-conventions, KBN-60).
    assert details["count"] == 1, details
    pair = details["malformed"][0]
    assert pair["column"] == "usage" and pair["attempt"] == attempt_damaged, details
    assert pair["card"] == damaged, details


# ---------------------------------------------------------------------------
# The bearer: the same authenticate scoped by the project (KBN-83's pattern)
# ---------------------------------------------------------------------------


def test_the_agents_reads_authenticate_the_bearer_scoped_by_the_project(played, call) -> None:
    """Both reads authenticate through the same `authenticate` scoped by the
    project (the KBN-83/85 pattern): a token that reaches neither the project,
    the board, nor the bearer scheme is refused the very codes the rest of the
    GET surface is refused with — `SCOPE_DENIED` for another project's token,
    `UNKNOWN_TOKEN` for one that presents nothing — at both routes."""

    other = played["tokens"]["kild"]  # type: ignore[index]
    _agent(call, "guarded", level=1)
    actor = _actor_id("guarded")
    routes = (
        "/projects/kaban/agents",
        f"/projects/kaban/agents/{actor}/stats",
    )
    with served() as client:
        for route in routes:
            wrong_project = client.get(route, headers=bearer(other))
            assert wrong_project.status_code == REFUSAL_STATUS, route
            assert wrong_project.json()["error"]["code"] == "SCOPE_DENIED", route

            unknown = client.get(route, headers=bearer("not-a-token"))
            assert unknown.status_code == REFUSAL_STATUS, route
            assert unknown.json()["error"]["code"] == "UNKNOWN_TOKEN", route


# ---------------------------------------------------------------------------
# Source pins (the KBN-81/82/84/85 pattern): routes, no door, no M4 action
# ---------------------------------------------------------------------------


def test_the_page_reads_the_registry_and_stats_routes() -> None:
    """The consumption half of registry-lists and stats-compute, pinned at the
    source: the page's API module reads the registry route
    (`/projects/{ref}/agents`) and the stats route
    (`/projects/{ref}/agents/{actor_id}/stats`), and the backend's own OpenAPI
    route table — the working authority (the KBN-85 picture) — owns exactly
    those two GET routes. pytest cannot run the React page, so this is the fact
    it can carry; the build gate carries the rest."""

    source = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    assert re.search(r"/projects/\$\{[^}]+\}/agents`", source), (
        "frontend/src/api.ts no longer reads the registry route "
        "`/projects/{ref}/agents` (docs/08 Agents: Registry)"
    )
    assert re.search(
        r"/projects/\$\{[^}]+\}/agents/\$\{[^}]+\}/stats", source
    ), (
        "frontend/src/api.ts no longer reads the stats route "
        "`/projects/{ref}/agents/{actor_id}/stats` (docs/08 Agents: per-agent stats)"
    )
    application, _door = create_app()
    schema = application.openapi()
    get_paths = {path for path, ops in schema["paths"].items() if "get" in ops}
    assert "/projects/{ref}/agents" in get_paths, (
        "the backend has no GET /projects/{ref}/agents for the registry to read"
    )
    assert "/projects/{ref}/agents/{actor_id}/stats" in get_paths, (
        "the backend has no GET /projects/{ref}/agents/{actor_id}/stats for the "
        "stats to read"
    )


def test_the_agents_page_holds_no_door_and_renders_no_m4_action() -> None:
    """the-page-renders-no-m4-action, the provable half: the page renders no
    action the milestone does not name. Pause and token rotation are M4
    (docs/10) and the deferral is recorded in a card comment; what pytest
    carries is the fact the source can hold — every fetch the agents page and
    its read module make is a GET (the KBN-84 no-write-door pattern), the page
    module holds no `fetch` of its own (the KBN-85 no-door pattern), and no
    write verb rides the agents' reads. An action the milestone did name would
    be a write door, and this pin goes red over one."""

    agents = (FRONTEND / "src" / "Agents.tsx").read_text(encoding="utf-8")
    api = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    # The page module holds no door of its own: every read rides `api.ts`.
    assert "fetch(" not in agents, (
        "frontend/src/Agents.tsx grew a fetch of its own — the page calls the "
        "reads through the layer modules, it holds no door of its own"
    )
    # No write door behind the page: neither the page nor the read module it
    # calls specifies a write HTTP method — every fetch is a GET.
    write_door = re.compile(r'method:\s*["\']?(POST|PUT|PATCH|DELETE)')
    for name, source in (("Agents.tsx", agents), ("api.ts", api)):
        assert not write_door.search(source), (
            f"frontend/src/{name} grew a write door behind the agents page — the "
            "page renders no action the milestone does not name (pause and token "
            "rotation are M4, docs/10)"
        )