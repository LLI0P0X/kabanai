"""KBN-69: the debrief close settles the two facts the completion close already settled.

docs/05 "The close ends the working state" used to state its rule for `complete_attempt`
alone and name the debrief path as a hole beside it: a producer that filed its own
`post_debrief` was left `working` in the registry and its card kept naming it as
assignee, because nothing else would settle them. The sweep selects rows whose `status`
is still `leased` and a debriefed row is `failed` (KBN-66's one-closure rule), `claim`
only re-asserts `working`, and a hand `release` is a human verb that also moves the
stage. So the two facts settled at the close or not at all.

The fix is one settle, called by both closes, inside the close's own transaction: the
mirror through `cards.service.set_assignee`, the registry through `actors.service
.set_status`, under the level guard (`level_of` answers `None` for a human, and
`set_status` answers `UNKNOWN_ACTOR` for one) and the liveness predicate
(`attempts.repo.live_for`, asked for a live lease on a card **other than** the one being
closed). This file walks the real verbs and reads the two settled facts off the tables
they live in — `agents.status` and `cards.assignee_actor_id` — never off the feed, which
carries the copy of a fact and not the fact itself (docs/09).

One test per acceptance item:

* **settle-on-debrief** — an agent's own debrief on the only card it holds leaves it
  `idle`, read off the `agents` row;
* **settle-clears-the-mirror** — the debriefed card stops naming its producer whatever
  stage the failure routing moved it to;
* **one-settle-per-close** — the predicate is *live*, not `status='leased'`: another live
  lease keeps the producer `working`, a dead-but-unswept one does not;
* **routing-and-sweep-unchanged** — the docs/02 routing lands as it landed before, a
  swept lease still lands `offline`, and no attempt is closed twice;
* **a-humans-debrief-settles-the-mirror-only** — a human's debrief clears the mirror and
  writes nothing to the registry, and no unguarded `set_status` call appears in the module.

The walks run at the terminal because the acceptance items are about what the settle
does, not about which door carries it: both doors reach `attempts.service.post_debrief`
(docs/06), so one settle is one settle however the ask arrives. Caps, TTLs and ticks are
settings (`KABANAI_LEASE__AGENT_TTL_MIN`, `KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS`,
`KABANAI_HOUSEKEEPING__TICK_S`), never literals here, and the clock is moved through the
board's one time source (`core.dtime.now`) the way tests/test_dead_lease_window.py moves
it. The moment-2 precondition is **read**, not assumed: every test that stands in the
dead-but-unswept window says so from `dead_leases` before it asks a question.

What this file deliberately does not pin: the routing table itself (docs/02's seven rows
are walked by tests/test_debrief_routing.py), `last_seen_at` (the heartbeat owns that
column), any new event type or refusal code (none was added), and the two actors the
live board left stranded `working` before this card landed — a repair pass over rows
that are already wrong is not this card's work, and touching the live registry to settle
them would be exactly the unscoped write CLAUDE.md forbids.
"""

import ast
import asyncio
from datetime import timedelta
from pathlib import Path

import kabanai.core.dtime as dtime
import pytest
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.main import housekeeping
from kabanai.modules.actors.repo import find_agent
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.repo import dead_leases
from kabanai.modules.attempts.service import FAILURE_CLASS_TIMEOUT, history
from kabanai.modules.cards.service import find_card, raw
from kabanai.modules.projects.service import find_project

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICE = REPO_ROOT / "backend" / "kabanai" / "modules" / "attempts" / "service.py"

#: The project the `played` fixture owns, and the human it created with it.
PROJECT = "kaban"
OWNER = "llipox"

#: The lease window these tests age past. One minute is the shortest window the claim's
#: own entry gate still calls live (docs/02), so a claim can open a lease that later dies.
TTL_MIN = 1

#: A failure a session saw for a reason — the fact a debrief exists to carry.
SUMMARY = "the suite went red on a card this session could not finish"

#: docs/02's routing table, the four destinations these walks exercise: two stages, one
#: of them reached only by a level-2 producer, plus the two `ready` rows with an extra
#: effect (`needs_human`, and the `infra-fix` card behind a `blocked_by` link).
ROUTED = (
    ("test_fail", "ready", None),
    ("spec_unclear", "refinement", None),
    ("access", "ready", {"needs_human": True}),
    ("env", "ready", None),
)


# ------------------------------------------------------------------ the board side


def _agent(call, name: str, level: int = 2) -> str:
    """A level-`level` agent of this test's board. Level 2 is the default because
    `spec_unclear` routes to `refinement`, which docs/02 reserves to level 2."""

    code, _body, err = call(["agent", "add", name, "--project", PROJECT, "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    return name


def _card(call, title: str) -> str:
    """A `ready` card in `kaban`, shaped there by the owner (docs/02: a claim is only
    legal from `ready`)."""

    code, body, err = call(
        ["card", "add", "--project", PROJECT, "--actor", OWNER, "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    key = str(body["key"])
    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", OWNER, "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"
    return key


def _claim(call, key: str, actor: str) -> str:
    """The producer's lease: the attempt id the close will settle."""

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim of {key}: {err}"
    return str(body["attempt"])


def _debrief(call, attempt: str, failure_class: str, *, summary: str = SUMMARY) -> dict:
    """The debrief itself. The terminal names no actor: the bearer of the MCP door is
    the producer, and at the terminal the mover is the attempt's own actor."""

    code, body, err = call(
        ["attempt", "debrief", attempt, "--class", failure_class, "--summary", summary]
    )
    assert code == 0, f"the board refused the debrief: {err}"
    return dict(body)


async def _status(name: str) -> str | None:
    """An actor's `agents.status`, read off the registry table and not off the feed."""

    async with readonly() as conn:
        who = await actor_of(conn, name)
        agent = await find_agent(conn, who.id)
    return None if agent is None else agent.status


async def _row(card_ref: str) -> dict:
    """The exact `cards` row: its stage and its assignee mirror."""

    async with readonly() as conn:
        return await raw(conn, card_ref=card_ref)


async def _attempts(card_ref: str) -> list:
    """This card's attempt rows, newest first, with the columns the verbs write."""

    async with readonly() as conn:
        return list(await history(conn, card_ref=card_ref))


async def _dead_of(card_ref: str) -> list[str]:
    """This card's leases that died and were not swept — the moment-2 precondition."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return [row.id for row in await dead_leases(conn) if row.card_id == card.id]


async def _events(card_ref: str | None = None) -> list:
    """The feed, scoped to one card or to the whole project.

    `feed` filters on the card **id** while every caller here holds a key (docs/03:
    `card_links` and the events store ids, doors speak keys), so the key is resolved
    before the query rather than passed through.
    """

    async with readonly() as conn:
        card_id = None if card_ref is None else (await find_card(conn, card_ref)).id
        project = None if card_ref else (await find_project(conn, PROJECT)).id
        return list(await feed(conn, project_id=project, card_id=card_id))


async def _actor_id(name: str) -> str:
    async with readonly() as conn:
        return (await actor_of(conn, name)).id


def _lease_died(monkeypatch) -> None:
    """Move the board's clock past the window, so a lease is dead and — unswept — still
    `leased`. `core.dtime.now` is the board's one time source, which is how `live_for`
    stops seeing the row while `dead_leases` still does."""

    real = dtime.now
    monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=TTL_MIN + 1))


# ------------------------------------------------------------------ the module side


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    found: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            found[id(child)] = node
    return found


def _enclosing(
    node: ast.AST, parents: dict[int, ast.AST], kind: type[ast.AST]
) -> ast.AST | None:
    """The nearest ancestor of `node` that is a `kind`, or `None` at the module root."""

    cursor = parents.get(id(node))
    while cursor is not None and not isinstance(cursor, kind):
        cursor = parents.get(id(cursor))
    return cursor


def _level_names(func: ast.AST) -> set[str]:
    """The names one function binds from a `level_of(...)` call.

    The `await` is unwrapped: every call site in this module writes `x = await level_of(...)`,
    so an AST that compared the assigned value to a bare `ast.Call` would find no binding at
    all and report every guarded write as unguarded — a guard that cries wolf is no guard.
    """

    names: set[str] = set()
    for node in ast.walk(func):
        if not isinstance(node, ast.Assign):
            continue
        value = node.value.value if isinstance(node.value, ast.Await) else node.value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "level_of"
        ):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _guards_with(test: ast.expr, names: set[str]) -> bool:
    """True when `test` is `name is not None` (or `is None`) for a level-bound name."""

    if not isinstance(test, ast.Compare) or not isinstance(test.left, ast.Name):
        return False
    return test.left.id in names and any(
        isinstance(op, (ast.Is, ast.IsNot))
        and isinstance(side, ast.Constant)
        and side.value is None
        for op, side in zip(test.ops, test.comparators, strict=True)
    )


def _unguarded_status_writes() -> list[int]:
    """Line numbers of every `set_status(...)` call in the attempts module that no level
    guard encloses.

    The rule is structural and the reading is structural too (the precedent
    tests/test_no_git.py set): a registry write is guarded when an enclosing `if` tests a
    name **bound from `level_of(...)`** against `None`. Both halves matter — any
    `x is not None` would pass a looser scan and still write the registry for an actor
    with no `agents` row, which is what `set_status` refuses with `UNKNOWN_ACTOR` ("only
    agents carry a status"). Comments and docstrings are not in the AST, so prose about
    the guard is not evidence of it, in either direction.
    """

    tree = ast.parse(SERVICE.read_text(encoding="utf-8"), filename=str(SERVICE))
    parents = _parents(tree)
    unguarded: list[int] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "set_status"
        ):
            continue
        func = _enclosing(node, parents, ast.AsyncFunctionDef)
        names = _level_names(func) if func is not None else set()
        # Walk up to the nearest enclosing `if` that really is the level guard: an `if`
        # testing some other name against `None` does not guard a registry write.
        cursor = parents.get(id(node))
        while cursor is not None and not (
            isinstance(cursor, ast.If) and _guards_with(cursor.test, names)
        ):
            cursor = parents.get(id(cursor))
        if cursor is None:
            unguarded.append(node.lineno)
    return unguarded


# ------------------------------------------------------------------ the pins


def test_an_agents_own_debrief_leaves_it_idle(played, call) -> None:
    """Acceptance `settle-on-debrief`: the registry read, off the `agents` row.

    The walk is the whole loop a producer runs and never sees: the card is shaped to
    `ready`, an agent claims it — which marks the producer `working` and names it on the
    card's mirror — and the agent files its own debrief on that one card. When the call
    returns the producer is `idle`, read from `agents.status` and not from the feed: the
    `agent.status_changed` row is the feed copy of a fact that also lives in a column
    (docs/09), and a settle that wrote only the event would be the defect docs/04 and
    docs/09 exist to prevent.
    """

    worker = _agent(call, "worker")
    key = _card(call, "the only card this worker holds")

    attempt = _claim(call, key, worker)
    assert asyncio.run(_status(worker)) == "working", "the claim marked the producer working"
    assert asyncio.run(_row(key))["assignee_actor_id"] is not None, (
        "the claim named the producer on the mirror"
    )

    answer = _debrief(call, attempt, "test_fail")
    assert answer["status"] == "failed" and answer["outcome"] == "failure", (
        f"the debrief did not close its row: {answer}"
    )

    assert asyncio.run(_status(worker)) == "idle", (
        "docs/05: the actor that produced a closed attempt is no longer working when it "
        "holds no lease that is still live — and this was its only card"
    )
    changed = [row for row in asyncio.run(_events()) if row.type == "agent.status_changed"]
    assert [row.payload["to_status"] for row in changed] == ["working", "idle"], (
        "the registry moved twice — once for the claim, once for the settle — and the feed "
        f"copy of each is not the shape docs/09 registered: {changed}"
    )
    assert changed[-1].payload["from_status"] == "working", (
        "the settle's feed copy does not say what it moved off"
    )


@pytest.mark.parametrize(("failure_class", "destination", "flags"), ROUTED)
def test_the_debriefed_card_stops_naming_its_producer(
    played, call, failure_class: str, destination: str, flags: dict | None
) -> None:
    """Acceptance `settle-clears-the-mirror`, whatever stage the routing moved it to.

    One row of docs/02's table per run: the card lands where the class sends it, and the
    mirror no longer names the producer who filed the report that sent it. The point is
    that the two facts are independent — the routing moves the stage and the settle
    clears the mirror in the same transaction, so a card parked behind an `infra-fix`
    link, flagged `needs_human` or shaped back to `refinement` is never left still
    naming the actor who reported the failure on it.
    """

    worker = _agent(call, "producer")
    key = _card(call, f"a card that fails as {failure_class}")
    attempt = _claim(call, key, worker)

    _debrief(call, attempt, failure_class)

    card = asyncio.run(_row(key))
    assert card["stage"] == destination, f"{failure_class} routed to the wrong stage"
    assert card["assignee_actor_id"] is None, (
        f"{failure_class} routed the card but left it naming its producer as assignee"
    )
    if flags is not None:
        assert card["flags"] == flags, f"{failure_class} does not carry docs/02's flag"
    assert asyncio.run(_status(worker)) == "idle", "the same settle, every class"


def test_the_settle_asks_the_live_predicate_and_not_the_row_shape(
    played, call, monkeypatch
) -> None:
    """Acceptance `one-settle-per-close`: *live*, not `status='leased'`.

    Two halves, one agent, one clock. First the `unless`: with two leases live the
    producer stays `working` when it debriefs one of them, and only that card's mirror
    clears. Then the KBN-66 middle moment: the other lease dies and is **not** swept, so
    it still reads `status='leased'` while its stamp has passed — and a producer that
    debriefs a third card must go `idle` anyway, because holding it `working` on a lease
    the sweep is about to take away is exactly what docs/05 refuses. The dead row is
    left for the sweep: this settle buries nothing.
    """

    monkeypatch.setenv("KABANAI_LEASE__AGENT_TTL_MIN", str(TTL_MIN))
    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", "2")
    worker = _agent(call, "multi")
    first = _card(call, "the first of two live leases")
    second = _card(call, "the second of two live leases")
    third = _card(call, "the card debriefed while another lease lies dead")

    first_attempt = _claim(call, first, worker)
    second_attempt = _claim(call, second, worker)
    actor_id = asyncio.run(_actor_id(worker))
    assert asyncio.run(_status(worker)) == "working", "two live leases, one working producer"

    _debrief(call, first_attempt, "other")
    assert asyncio.run(_status(worker)) == "working", (
        f"docs/05: no longer working *unless it holds a lease that is still live* — "
        f"it still holds the one on {second}"
    )
    assert asyncio.run(_row(first))["assignee_actor_id"] is None, "this card's mirror cleared"
    assert asyncio.run(_row(second))["assignee_actor_id"] == actor_id, (
        "the other card's mirror is not this close's to clear"
    )

    _lease_died(monkeypatch)
    assert asyncio.run(_dead_of(second)) == [second_attempt], (
        "the moment these pins stand in: dead, and still `leased` because nothing swept it"
    )
    third_attempt = _claim(call, third, worker)

    _debrief(call, third_attempt, "other")
    assert asyncio.run(_status(worker)) == "idle", (
        "a dead-but-unswept other lease is not a reason to stay `working` (docs/05)"
    )
    assert asyncio.run(_row(second))["assignee_actor_id"] == actor_id, (
        "the dead lease and its mirror are the sweep's, not this settle's"
    )
    assert [row.status for row in asyncio.run(_attempts(second))] == ["leased"], (
        "the settle did not close the sweep's row"
    )


def test_routing_sweep_and_one_closure_survive_the_settle(played, call, monkeypatch) -> None:
    """Acceptance `routing-and-sweep-unchanged`: the settle changed nothing else.

    Three facts, walked in order on one board. (1) The routing lands where docs/02 says
    and the audit row says what it did — `spec_unclear` shapes the card back to
    `refinement`, attributed to the producer. (2) The same debrief filed twice closes the
    attempt once: the second call answers the row it already closed and writes no second
    `attempt.debriefed`, which is docs/06's idempotency and KBN-66's one-closure rule
    meeting here. (3) A lease that dies and **is** swept still lands the producer
    `offline` — the sweep owns that word and this settle does not reach it — while the
    debriefed row keeps its own status and its own class.
    """

    monkeypatch.setenv("KABANAI_LEASE__AGENT_TTL_MIN", str(TTL_MIN))
    monkeypatch.setenv("KABANAI_HOUSEKEEPING__TICK_S", "0")
    router = _agent(call, "router")
    routed = _card(call, "a card shaped back by its own debrief")
    swept = _card(call, "a card whose worker never came back")

    attempt = _claim(call, routed, router)
    _debrief(call, attempt, "spec_unclear")
    assert asyncio.run(_row(routed))["stage"] == "refinement", "docs/02's `spec_unclear` row"
    # Pinned by both ends of the move: the shaping walk above also visits `refinement`,
    # so "went to refinement" on its own does not single out the routing.
    moves = [
        row
        for row in asyncio.run(_events(routed))
        if row.type == "card.moved"
        and (row.payload["from_stage"], row.payload["to_stage"]) == ("in_progress", "refinement")
    ]
    assert len(moves) == 1, f"the routing moved the card {len(moves)} times: {moves}"
    assert moves[0].payload["reason"] == "debrief routed as spec_unclear", (
        f"the routing's audit row does not say what it did: {moves[0].payload}"
    )
    assert moves[0].actor_id == asyncio.run(_actor_id(router)), (
        "docs/02: the move is credited to the producer who reported the failure"
    )

    again = _debrief(call, attempt, "spec_unclear")
    assert again["status"] == "failed", "the second filing answered a different row"
    debriefs = [row for row in asyncio.run(_events(routed)) if row.type == "attempt.debriefed"]
    assert len(debriefs) == 1, f"one debrief, filed twice, closed the attempt twice: {debriefs}"

    quiet = _claim(call, swept, router)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead_of(swept)) == [quiet], "the lease died and nothing swept it yet"
    asyncio.run(housekeeping())

    quiet_rows = asyncio.run(_attempts(swept))
    assert [(row.id, row.status) for row in quiet_rows] == [(quiet, "expired")], (
        "the sweep owns the closure of a lease nobody reported on"
    )
    assert quiet_rows[0].failure_class == FAILURE_CLASS_TIMEOUT, "the sweep's own class"
    assert asyncio.run(_status(router)) == "offline", (
        "a swept lease still lands the producer offline — the settle does not reach it"
    )
    assert [row.status for row in asyncio.run(_attempts(routed))] == ["failed"], (
        "the sweep neither reclosed the debriefed row nor replaced its class"
    )
    assert "attempt.expired" not in [row.type for row in asyncio.run(_events(routed))], (
        "the sweep spoke about the reported card not at all"
    )


def test_a_humans_debrief_settles_the_mirror_only(played, call) -> None:
    """Acceptance `a-humans-debrief-settles-the-mirror-only`, in both of its halves.

    The behavioural half: a human claims a card and files its own debrief, the mirror
    clears and the registry is untouched. That the call answers at all is load-bearing —
    `set_status` refuses an actor with no `agents` row with `UNKNOWN_ACTOR` ("only agents
    carry a status"), so an unguarded write would roll the whole debrief back rather than
    settle quietly. The structural half reads the module: every `set_status(...)` call in
    `attempts/service.py` sits inside an `if ... is not None`, which is the shape the
    level guard takes, so no future close can settle a registry row without asking
    whether the actor is an agent first.
    """

    human = OWNER
    key = _card(call, "a card a human works and reports on itself")
    attempt = _claim(call, key, human)
    assert asyncio.run(_status(human)) is None, "a human carries no registry row to settle"

    answer = _debrief(call, attempt, "other")
    assert answer["status"] == "failed", f"the human's debrief did not close: {answer}"

    card = asyncio.run(_row(key))
    assert card["assignee_actor_id"] is None, "a human's close settles the mirror too"
    assert card["stage"] == "ready", "and routes the card by its own `failure_class`"
    assert asyncio.run(_status(human)) is None, "and writes nothing to the registry"
    assert not [row for row in asyncio.run(_events()) if row.type == "agent.status_changed"], (
        "a human's debrief published a registry event it has no row to audit"
    )

    assert _unguarded_status_writes() == [], (
        "an unguarded `set_status` call in attempts/service.py: a registry write with no "
        "level guard in front of it"
    )