"""M0's DONE test: one card driven through all seven stages by the CLI alone.

The branch state is reported by hand and stored in `card_branches` — the server
ran no git to learn it (docs/07, task.md §1). The refusals asserted below are the
docs/02 state machine refusing what it must: a claim off `ready`, `review_queue`
before the attempt closed with its declared verification reported ok, a reviewer
who produced the attempt, a branch outside the card's namespace, `done` with
nothing merged. Adding a second project and a second human changes no schema.

KBN-37 added the three agent walks at the end, on docs/05 "The close ends the
working state": an agent's own close leaves it `idle` (unless another lease is
*actually live*) and its card row no longer names an assignee, asserted by reading
the `cards` row and the `agents` row back after the close — not an event row. The
seven-stage walk above is a *human's*, and that is what proves the guard: an
unguarded status write would answer `UNKNOWN_ACTOR` ("only agents carry a status")
and its `attempt complete` would go red, so its `code == 0` there is load-bearing
for this card, not a leftover. The human walk touches no registry row for its
producer either. The dead-not-yet-swept walk moves the board's one time source
(`core.dtime.now`) and sets its lease window and its concurrent-lease cap through
the named settings (`KABANAI_LEASE__AGENT_TTL_MIN`,
`KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS`, `KABANAI_HOUSEKEEPING__TICK_S` — the
test hook docs/09 documents), the way tests/test_lease_expiry.py does; no number
in these tests is a literal a service or a test invented.
"""

import asyncio
from datetime import timedelta

import kabanai.core.dtime as dtime
from kabanai.core.db import readonly
from kabanai.main import housekeeping
from kabanai.modules.actors.repo import find_agent
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.repo import dead_leases
from kabanai.modules.attempts.service import history
from kabanai.modules.cards.service import find_card, raw
from sqlalchemy import inspect as sa_inspect

#: The seven stages of docs/02, in the order a card walks them. A stage is visited
#: once, so this tuple is also what the audit rows must spell out.
STAGE_ORDER = ("backlog", "refinement", "ready", "in_progress", "review_queue", "in_review", "done")


def tables_of_board() -> frozenset[str]:
    """Table names of the board `KABANAI_DB` names, read from the file itself."""

    async def _read() -> set[str]:
        async with readonly() as conn:
            return await conn.run_sync(lambda conn: set(sa_inspect(conn).get_table_names()))

    return frozenset(asyncio.run(_read()))


def test_one_card_through_all_seven_stages(call, refusal_code) -> None:
    """Every stage reached, every refusal earned, one audit row per mutation."""

    code, project, _ = call(
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"]
    )
    assert code == 0 and project["prefix"] == "KBN"
    code, member, _ = call(["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"])
    assert code == 0 and member["actor"]

    code, card, _ = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "drive one card through the board",
            "--verification",
            "uv run ruff check .|lint must stay clean",
        ]
    )
    assert code == 0 and card["key"] == "KBN-1"
    key = str(card["key"])
    seen: list[str] = [str(card["stage"])]

    # A claim is only legal from `ready`: the state machine says so, the CLI relays.
    code, _body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE", "a backlog card may not be claimed"

    for stage, reason in (("refinement", "the spec was shaped"), ("ready", "the spec is clear")):
        code, moved, _ = call(
            [
                "card",
                "move",
                key,
                "--to",
                stage,
                "--actor",
                "llipox",
                "--reason",
                reason,
            ]
        )
        assert code == 0 and moved["stage"] == stage
        seen.append(stage)

    code, claimed, _ = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0 and claimed["stage"] == "in_progress"
    seen.append(str(claimed["stage"]))
    attempt = str(claimed["attempt"])

    # review_queue before the attempt closed honestly is refused, not truncated.
    code, _body, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            "llipox",
            "--reason",
            "jumping ahead",
        ]
    )
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE"

    code, closed, _ = call(
        [
            "attempt",
            "complete",
            attempt,
            "--outcome",
            "success",
            "--verification",
            "uv run ruff check .|ok|lint clean",
        ]
    )
    assert code == 0 and closed["status"] == "completed" and closed["outcome"] == "success"
    code, moved, _ = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            "llipox",
            "--reason",
            "verification reported ok",
        ]
    )
    assert code == 0 and moved["stage"] == "review_queue"
    seen.append("review_queue")

    # The actor that produced the attempt may not review its own work (docs/02).
    code, _body, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "in_review",
            "--actor",
            "llipox",
            "--reason",
            "I produced it",
        ]
    )
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE"
    code, moved, _ = call(
        [
            "card",
            "move",
            key,
            "--to",
            "in_review",
            "--actor",
            "nadia",
            "--reason",
            "maintainer approved",
        ]
    )
    assert code == 0 and moved["stage"] == "in_review"
    seen.append("in_review")

    # A branch outside the card's namespace is refused; the merged report lands.
    code, _body, err = call(["branch", "link", key, "feature/KBN-1-any", "--actor", "llipox"])
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE"
    branch = "kaban/KBN-1-cli-walk"
    code, linked, _ = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0 and linked["status"] == "open"
    code, reported, _ = call(
        ["branch", "report", key, branch, "merged", "271eebf", "--actor", "llipox"]
    )
    assert code == 0 and reported["status"] == "merged" and reported["head_sha"] == "271eebf"

    # `done` requires a merged branch in the ledger: the report above made it true.
    code, moved, _ = call(
        [
            "card",
            "move",
            key,
            "--to",
            "done",
            "--actor",
            "nadia",
            "--reason",
            "branch merged",
        ]
    )
    assert code == 0 and moved["stage"] == "done"
    seen.append("done")
    assert seen == list(STAGE_ORDER), f"the walk visited {seen}, not all seven stages"

    code, shown, _ = call(["card", "show", key])
    assert code == 0 and shown["stage"] == "done" and shown["branch"] == branch

    _code, events, _err = call(["events", "show", "--project", "kaban", "--limit", "200"])
    moved_rows = [row for row in events if row["type"] == "card.moved"]
    assert len(moved_rows) == len(STAGE_ORDER) - 1, f"{len(moved_rows)} moves recorded"
    assert [row["payload"]["to_stage"] for row in moved_rows] == list(STAGE_ORDER[1:])


def test_a_second_project_and_human_need_no_schema_change(call) -> None:
    """Multi-user, multi-project is columns M0 already shipped (docs/03)."""

    before = tables_of_board()
    code, first, _ = call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])
    assert code == 0 and first["prefix"] == "KBN"
    code, _body, _ = call(["project", "add", "kild", "--prefix", "KLD", "--owner", "pavel"])
    assert code == 0
    code, card, _ = call(
        [
            "card",
            "add",
            "--project",
            "kild",
            "--actor",
            "pavel",
            "--title",
            "second project card",
        ]
    )
    assert code == 0 and card["key"] == "KLD-1"
    assert tables_of_board() == before, "the second project needed a new table"
    _code, events, _err = call(["events", "show", "--project", "kild", "--limit", "50"])
    assert {row["type"] for row in events} >= {
        "project.created",
        "actor.registered",
        "card.created",
    }, "the second project wrote no audit rows"


#: The lease window the dead-lease walk ages past. It is a named settings key
#: (`lease.agent_ttl_min`, docs/05-leases), never a number a test or a service
#: invented — the same hook tests/test_lease_expiry.py uses, and one minute is the
#: shortest window a claim still calls live on arrival.
AGENT_TTL_MIN = 1


def _board_with_agent(call, level: str = "1") -> str:
    """A project and one registered agent: returns the agent's actor id."""

    code, _body, err = call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])
    assert code == 0, f"the board refused its own project: {err}"
    code, agent, err = call(["agent", "add", "runner", "--project", "kaban", "--level", level])
    assert code == 0, f"the board refused the agent: {err}"
    return str(agent["actor"])


def _shaped_card(call, title: str) -> str:
    """A card an agent may claim: added, then moved to `ready` by the owner
    (docs/02: a claim is only legal from `ready`)."""

    code, card, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    key = str(card["key"])
    for stage, reason in (("refinement", "the spec was shaped"), ("ready", "the spec is clear")):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the move to {stage}: {err}"
    return key


def _agent_claim(call, key: str, name: str = "runner") -> str:
    """The agent's own claim — the walk's first moment: the attempt id it leases."""

    code, body, err = call(["attempt", "claim", key, "--actor", name])
    assert code == 0, f"the board refused the agent's claim of {key}: {err}"
    return str(body["attempt"])


def _agent_close(call, attempt: str) -> None:
    """The agent's own honest close: `complete_attempt`, no sweep and no hand
    `release`. The card declares no verification command, so nothing is owed at
    the close (docs/06 asks `INCOMPLETE_VERIFICATION` for the *declared* ones);
    one honest item is reported anyway."""

    code, body, err = call(
        [
            "attempt",
            "complete",
            attempt,
            "--outcome",
            "success",
            "--verification",
            "uv run pytest -q|ok|suite green",
        ]
    )
    assert code == 0, f"the board refused the agent's own close: {err}"
    assert body["status"] == "completed" and body["outcome"] == "success"


async def _agent_status(name: str = "runner") -> str:
    """The producer's registry read: `agents.status`, the column this card settles —
    the same two-step read tests/test_lease_expiry.py makes."""

    async with readonly() as conn:
        who = await actor_of(conn, name)
        agent = await find_agent(conn, who.id)
    assert agent is not None, f"actor {name} has no agent row to carry a status"
    return agent.status


async def _card_row(card_ref: str) -> dict:
    """The exact `cards` row — stage and the assignee mirror. Acceptance item 3
    asks for this read, the row and not an event row: a fact that lives only in
    the feed is lost by the next query that wants it (docs/04, docs/09)."""

    async with readonly() as conn:
        return await raw(conn, card_ref=card_ref)


async def _attempt_statuses(card_ref: str) -> list[str]:
    """This card's attempt rows, newest first, as their `status`."""

    async with readonly() as conn:
        return [row.status for row in await history(conn, card_ref=card_ref)]


async def _dead_of(card_ref: str) -> list[str]:
    """This card's leases that have died and were not yet swept (moment 2)."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return [row.id for row in await dead_leases(conn) if row.card_id == card.id]


def test_an_agent_close_leaves_it_idle_and_its_card_unassigned(call) -> None:
    """docs/05 "The close ends the working state", walked by an agent producer.

    The seven-stage walk above is a human's, and it is already the proof of the
    guard: an unguarded status write answers `UNKNOWN_ACTOR` ("only agents carry a
    status") and that walk's `attempt complete` would go red. This walk is the
    other half: claim → work → close, with the registry and the card row read back
    on both sides of the close. The claim marks the producer `working` and names it
    on the card's assignee mirror; the agent's own close — no sweep, no release,
    just `complete_attempt` — leaves the registry `idle` and the row no longer
    naming an assignee, while the card still sits `in_progress`: the close moves no
    stage, and a card with no assignee between this close and the actor's own stage
    move is the legitimate state docs/05 spells out.
    """

    actor = _board_with_agent(call)
    key = _shaped_card(call, "an agent closes this one")

    attempt = _agent_claim(call, key)
    assert asyncio.run(_agent_status()) == "working", "the claim marked the producer working"
    claimed = asyncio.run(_card_row(key))
    assert claimed["assignee_actor_id"] == actor, "the claim set the assignee mirror"
    assert claimed["stage"] == "in_progress", "the claim moved the card into `in_progress`"

    _agent_close(call, attempt)

    assert asyncio.run(_agent_status()) == "idle", (
        "the producing agent is no longer working: it closed its only lease (docs/05)"
    )
    card = asyncio.run(_card_row(key))
    assert card["assignee_actor_id"] is None, "the card row no longer names an assignee"
    assert card["stage"] == "in_progress", (
        "the close moved no stage — the mirror is clear while the card still waits "
        "for its actor's `move_stage`"
    )


def test_an_agent_that_still_holds_a_live_lease_stays_working(call, monkeypatch) -> None:
    """The ruling's *unless*: `idle` at the close only when no other lease is live.

    One agent, two live leases — legal because the cap is the named setting
    `worker.max_concurrent_attempts` (docs/05-pickup), raised through its env form,
    not a number this test invented. The first close must not settle the registry:
    the producer stays `working` on its still-live second lease, and only the last
    close ends the working state. Each close clears only its own card's mirror.
    """

    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", "2")
    actor = _board_with_agent(call)
    first = _shaped_card(call, "first of two")
    second = _shaped_card(call, "second of two")

    first_attempt = _agent_claim(call, first)
    second_attempt = _agent_claim(call, second)
    assert asyncio.run(_agent_status()) == "working", "two live leases, one working producer"
    assert asyncio.run(_attempt_statuses(second)) == ["leased"], "the second lease is live"

    _agent_close(call, first_attempt)

    assert asyncio.run(_agent_status()) == "working", (
        "docs/05: no longer working *unless it holds a lease that is still live* — "
        f"it still holds the one on {second}"
    )
    one = asyncio.run(_card_row(first))
    two = asyncio.run(_card_row(second))
    assert one["assignee_actor_id"] is None, "the closing card's mirror is cleared"
    assert two["assignee_actor_id"] == actor, "the other card's mirror is not this close's to clear"
    assert two["stage"] == "in_progress"

    _agent_close(call, second_attempt)

    assert asyncio.run(_agent_status()) == "idle", (
        "the close of the last live lease is the one that ends the working state"
    )
    settled = asyncio.run(_card_row(second))
    assert settled["assignee_actor_id"] is None, "the same settle, both cards"


def test_a_dead_other_lease_does_not_keep_the_producer_working(call, monkeypatch) -> None:
    """The predicate is *live*, not `status='leased'` — the KBN-66 middle moment.

    Both leases die (the clock is moved past `lease.agent_ttl_min`, as
    tests/test_lease_expiry.py moves it — the window itself is the settings key),
    the sweep never ticks in between, and the agent closes the first card late:
    legal, because the close asks the attempt row's `status` and never whether the
    lease is live (docs/02-rules). Its other row still reads `leased` but is
    unswept-dead, so it must **not** hold the producer `working` — that lease is
    the sweep's to bury, and stranding the registry on it is exactly what docs/05
    "The close ends the working state" refuses. The agent goes `idle` at the close;
    then the house ticks once (docs/09's documented hook: a non-positive tick sweeps
    once and stops) and the sweep owns the `offline` it has always owned.
    """

    monkeypatch.setenv("KABANAI_LEASE__AGENT_TTL_MIN", str(AGENT_TTL_MIN))
    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", "2")
    monkeypatch.setenv("KABANAI_HOUSEKEEPING__TICK_S", "0")
    actor = _board_with_agent(call)
    first = _shaped_card(call, "closed late")
    second = _shaped_card(call, "left to the sweep")

    first_attempt = _agent_claim(call, first)
    second_attempt = _agent_claim(call, second)

    real = dtime.now
    monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=AGENT_TTL_MIN + 1))
    assert asyncio.run(_dead_of(second)) == [second_attempt], "the second lease died, unswept"

    _agent_close(call, first_attempt)

    assert asyncio.run(_agent_status()) == "idle", (
        "a dead-not-yet-swept other lease is not a reason to stay `working` (docs/05)"
    )
    assert asyncio.run(_attempt_statuses(first)) == ["completed"], "the late close stands as closed"
    assert asyncio.run(_attempt_statuses(second)) == ["leased"], (
        "the other row is still `leased` — the close did not bury the sweep's row"
    )
    assert asyncio.run(_card_row(second))["assignee_actor_id"] == actor, (
        "the other card and its mirror are the sweep's, not this close's"
    )

    asyncio.run(housekeeping())

    assert asyncio.run(_agent_status()) == "offline", (
        "the sweep still owns `offline` for the lease it buries (docs/05 moment 3)"
    )
