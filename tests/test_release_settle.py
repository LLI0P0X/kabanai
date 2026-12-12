"""KBN-72: a hand release settles the registry the way every close settles it.

Two paths settled the same two facts docs/05 "The close ends the working state"
names and disagreed about one of them: `_settle_close` clears the card's
assignee mirror and, under the level guard, moves the producer to `idle`
**unless it holds a lease that is still live** (`attempts.repo.live_for`, asked
for a card other than the one being closed), while `release` restated that
guard instead of calling it and omitted the ask — it cleared the mirror and set
the producer `idle` unconditionally. Measured with the board's own verbs: an
agent claims a card, its stamp passes and nothing sweeps it — the moment-2
window docs/05 names — the agent claims a second card, which the capacity gate
allows because a dead lease is not live, and a human releases the first
attempt by hand. The registry then read `idle` while the second lease was
still live. The fix is the narrower reading docs/05 now names: `release` calls
the same settle, so the two paths agree about a lease that is still live.

One test per acceptance item:

* **release-agrees-with-the-settle** — both halves, read off the `agents`
  table: a producer holding another live lease stays `working` after a hand
  release of a dead-but-unswept lease (the measured scenario), and a producer
  holding no other live lease goes `idle`;
* **mirror-and-routing-still-land** — the hand release still clears the
  assignee mirror, still abandons the row and still sends the card back to
  `ready`, whatever the registry does: walked under both registry answers
  ("routing" here is the release's own move back to `ready`, not the docs/02
  failure table, which no release touches).

The walks run at the terminal because a hand release has no door in this build
(`attempts.service.release` is reached by the terminal — the absence of an MCP
tool is pinned by tests/test_dead_lease_window.py), and the settled facts are
read off the tables they live in — `agents.status` and `cards.assignee_actor_id`
— never off the feed, which carries the copy of a fact and not the fact itself
(docs/09). The lease window and the concurrent-lease cap are settings
(`KABANAI_LEASE__AGENT_TTL_MIN`, `KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS`),
never literals here, and the clock is moved through the board's one time source
(`core.dtime.now`) the way tests/test_debrief_settle.py moves it. The moment-2
precondition is **read**, not assumed: every walk says so from `dead_leases`
before it asks the board a question about the row, and no sweep runs anywhere
in this file — letting housekeeping tick would flatten the window into moment 3
and walk something else.

What this file deliberately does not pin: the routing table, `last_seen_at`
(the heartbeat owns it), any new event type or refusal code (none was added),
the attribution of the release's move (tests/test_dead_lease_window.py pins
it), and any repair pass over registry rows already wrong today.
"""

import asyncio
from datetime import timedelta

import kabanai.core.dtime as dtime
from kabanai.core.db import readonly
from kabanai.modules.actors.repo import find_agent
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.repo import dead_leases, live_for
from kabanai.modules.attempts.service import history
from kabanai.modules.cards.service import find_card, raw

#: The project the `played` fixture owns, and the human it created with it.
PROJECT = "kaban"
OWNER = "llipox"

#: The lease window these walks age past. One minute is the shortest window the
#: claim's own entry gate still calls live (docs/02), so a claim can open a lease
#: that later dies.
TTL_MIN = 1

#: The reason the human states — prose, and all the audit row carries of the ask.
REASON = "the session is gone; the board should not wait for it"


# ------------------------------------------------------------------ the board side


def _agent(call, name: str, level: int = 1) -> str:
    """A level-`level` agent of this test's board."""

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
    """The producer's lease: the attempt id a release will abandon."""

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim of {key}: {err}"
    return str(body["attempt"])


def _release(call, attempt: str) -> dict:
    """The human verb itself — `attempt release`, the only door a hand release has in
    this build."""

    code, body, err = call(["attempt", "release", attempt, "--actor", OWNER, "--reason", REASON])
    assert code == 0, f"the board refused the hand release: {err}"
    return dict(body)


async def _status(name: str) -> str | None:
    """An actor's `agents.status`, read off the registry table and not off the feed."""

    async with readonly() as conn:
        who = await actor_of(conn, name)
        agent = await find_agent(conn, who.id)
    return None if agent is None else agent.status


async def _actor_id(name: str) -> str:
    async with readonly() as conn:
        return (await actor_of(conn, name)).id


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


async def _live_cards(name: str) -> list[str]:
    """The keys of the cards whose leases are live for this actor — read through the
    board's own predicate (`attempts.repo.live_for`), the very filter the settle asks."""

    async with readonly() as conn:
        who = await actor_of(conn, name)
        held = await live_for(conn, actor_id=who.id)
        keys = []
        for row in held:
            card = await find_card(conn, row.card_id)
            keys.append(str(card.key))
        return sorted(keys)


def _lease_died(monkeypatch) -> None:
    """Move the board's clock past the window, so a lease is dead and — unswept — still
    `leased`. `core.dtime.now` is the board's one time source, which is how `live_for`
    stops seeing the row while `dead_leases` still does. No sweep runs anywhere in this
    file: letting housekeeping tick would flatten the window into moment 3 (docs/05 "The
    three moments of a lease") and walk something else."""

    real = dtime.now
    monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=TTL_MIN + 1))


# ------------------------------------------------------------------ the pins


def test_release_agrees_with_the_settle(played, call, monkeypatch) -> None:
    """Acceptance `release-agrees-with-the-settle`, both halves, off the `agents` table.

    The first half is the scenario the card measured: an agent claims a card, its stamp
    passes and nothing sweeps it — the moment-2 window, read from `dead_leases` before
    the question — the capacity gate lets it claim a second card because a dead lease is
    not live, and a human releases the first attempt by hand. The registry must read
    `working`: the producer still holds a lease that is live on a card other than the
    released one, which is the ask the settle makes and the restated guard omitted. The
    second half is the other answer: a producer whose released lease was its only one
    goes `idle`, the liveness ask having nothing to keep it `working`.
    """

    monkeypatch.setenv("KABANAI_LEASE__AGENT_TTL_MIN", str(TTL_MIN))
    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", "2")
    holder = _agent(call, "holder")
    first = _card(call, "the lease a human releases by hand")
    second = _card(call, "the lease still live when the release lands")

    first_attempt = _claim(call, first, holder)
    assert asyncio.run(_status(holder)) == "working", "the claim marked the producer working"

    _lease_died(monkeypatch)
    assert asyncio.run(_dead_of(first)) == [first_attempt], (
        "the moment these pins stand in: the stamp has passed and nothing has swept the row"
    )

    # The capacity gate allows this claim because a dead lease is not live — the measured
    # fact that puts two leases of different liveness under one producer.
    _claim(call, second, holder)
    assert asyncio.run(_live_cards(holder)) == [second], (
        "the other lease is live, read through the board's own predicate"
    )

    _release(call, first_attempt)

    assert asyncio.run(_status(holder)) == "working", (
        "docs/05: no longer working *unless it holds a lease that is still live* — the "
        f"hand release of {first} left the one on {second} live, and the registry must "
        "not read idle over it"
    )

    loner = _agent(call, "loner")
    third = _card(call, "the only card the second producer holds")
    third_attempt = _claim(call, third, loner)

    _release(call, third_attempt)

    assert asyncio.run(_status(loner)) == "idle", (
        "a producer holding no other live lease goes idle — the same settle, the other answer"
    )


def test_mirror_and_routing_still_land(played, call, monkeypatch) -> None:
    """Acceptance `mirror-and-routing-still-land`, under both registry answers.

    "Whatever the registry does": the three card-side facts of a hand release — the
    mirror cleared, the row abandoned, the card back in `ready` — are walked twice on
    one board. Once under the measured moment-2 scenario, where the registry stays
    `working` because the producer holds another live lease, and once under the released
    lease being the producer's only one, where it goes `idle`. The settle answers the
    registry, and none of the three is the settle's to change. No sweep runs in either
    walk, and the live lease's row and mirror are read back untouched.
    """

    monkeypatch.setenv("KABANAI_LEASE__AGENT_TTL_MIN", str(TTL_MIN))
    monkeypatch.setenv("KABANAI_WORKER__MAX_CONCURRENT_ATTEMPTS", "2")
    holder = _agent(call, "holder")
    first = _card(call, "the released lease's card")
    second = _card(call, "the live lease's card")

    first_attempt = _claim(call, first, holder)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead_of(first)) == [first_attempt], "the window, read not assumed"
    _claim(call, second, holder)

    answer = _release(call, first_attempt)
    assert answer == {"attempt": first_attempt, "status": "abandoned"}, (
        f"the release did not answer the abandoned row: {answer}"
    )

    # The registry answered `working` — and the three card-side facts landed anyway.
    assert asyncio.run(_status(holder)) == "working", "the producer holds the live second lease"
    rows = asyncio.run(_attempts(first))
    assert [(row.id, row.status) for row in rows] == [(first_attempt, "abandoned")], (
        "the row is abandoned by hand"
    )
    assert rows[0].ended_at, "closed, and it says when"
    card = asyncio.run(_row(first))
    assert card["assignee_actor_id"] is None, (
        "the mirror is cleared whatever the registry does"
    )
    assert card["stage"] == "ready", "the card is back in the queue"
    assert asyncio.run(_dead_of(first)) == [], (
        "the sweep's own selector has already let this row go"
    )

    # Nothing else was flattened: the live lease and its mirror are untouched, and no
    # sweep ran between the release and these reads.
    assert [row.status for row in asyncio.run(_attempts(second))] == ["leased"], (
        "the live lease's row is the producer's, not the release's"
    )
    assert asyncio.run(_row(second))["assignee_actor_id"] == asyncio.run(_actor_id(holder)), (
        "the other card's mirror is not this release's to clear"
    )

    loner = _agent(call, "loner")
    third = _card(call, "the only card the second producer holds")
    third_attempt = _claim(call, third, loner)

    _release(call, third_attempt)

    assert asyncio.run(_status(loner)) == "idle", "the registry's other answer"
    rows = asyncio.run(_attempts(third))
    assert [(row.id, row.status) for row in rows] == [(third_attempt, "abandoned")], (
        "the row is abandoned under the idle answer too"
    )
    card = asyncio.run(_row(third))
    assert card["assignee_actor_id"] is None, "the mirror clears under both answers"
    assert card["stage"] == "ready", "and the card is back in the queue under both"