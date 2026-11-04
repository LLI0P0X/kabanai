"""KBN-4: a dead lease closes the card it was holding (docs/02, docs/03, docs/05).

The closure is the house's, never the agent's: housekeeping marks a lease whose
`lease_expires_at` passed as `status=expired`, files the auto `timeout` debrief
whose text comes from the `guidance.timeout_debrief` setting, clears the card's
assignee mirror, returns the card to `ready` and marks the holder offline — so a
session that died or forgot leaves no card stranded in `in_progress` and no lease
nobody can renew. The sweep runs on the server tick (`housekeeping.tick_s`); a
non-positive tick is docs/09's documented test hook (sweep once and stop), and the
window these tests cross is a settings key (`KABANAI_LEASE__AGENT_TTL_MIN`), never
a number a service invented.

A lease still gets a real window at claim time, and the clock is what passes: a TTL
of zero would die on arrival, before the claim's own entry gate (docs/02: `ready ->
in_progress` needs the live lease held by the mover) could see it. docs/03-notes
defines a lease as live iff `status='leased' AND lease_expires_at > now`, so the test
moves the board's one time source (`core.dtime.now`) past the window rather than
sleeping through it — same meaning, deterministic in milliseconds.

Four things are pinned: the sweep's own closure (the row it closes, the two audit
rows it writes, the card back to `ready`, the cleared mirror, the offline holder),
the card being claimable again afterwards, a dead lease refusing a renewal
(`STALE_LEASE` rather than a touch), and the house's timeouts counting toward the
attempt budget — a card the house closed twice at one level escalates, and the
level that can no longer claim it answers `LEVEL_REQUIRED`.

KBN-67 added the half the first pin left open: the class and the summary the sweep
claims are **columns** on the row it closes, and the board's own reads of that row —
`card show --payload` (docs/06 `get_card`, whose "Previous attempts" section is
rendered from the columns) and `attempt history --card` (`get_attempts`) — answer
them, so the attempt that follows a death it did not choose can read what happened.
The event rows stay the *feed copy* of the same fact (docs/04, docs/09), which is why
the feed pins above stay, and `outcome` stays NULL — the one column docs/03-notes
excuses for a swept row.

The CLI walks stay synchronous (the CLI owns an event loop) and read the board
through `asyncio.run` around a helper, the pattern tests/test_budget_caps.py uses.
"""

import asyncio
from datetime import timedelta

import kabanai.core.dtime as dtime
from kabanai.core.config import Guidance, resolve_project_settings
from kabanai.core.db import readonly
from kabanai.core.errors import LEVEL_REQUIRED, STALE_LEASE
from kabanai.core.limits import count_tokens
from kabanai.events.bus import feed
from kabanai.main import housekeeping
from kabanai.modules.actors.repo import find_agent
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.repo import dead_leases
from kabanai.modules.attempts.service import FAILURE_CLASS_TIMEOUT, history
from kabanai.modules.cards.service import find_card, raw

#: the settings keys these tests move, both of them a named key rather than a
#: number a service invented: the lease TTL is one minute (the shortest window the
#: claim's entry gate still calls live — a TTL of zero is dead on arrival, so the
#: claim itself would refuse), and a non-positive housekeeping tick is docs/09's
#: documented hook (sweep once, then stop).
LEASE_TTL_MIN = 1
SETTINGS = {
    "KABANAI_LEASE__AGENT_TTL_MIN": str(LEASE_TTL_MIN),
    "KABANAI_HOUSEKEEPING__TICK_S": "0",
}


def _sweep_once(monkeypatch) -> None:
    """This test's board: a one-minute lease window, and a house that sweeps once."""

    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)


def _lease_expiry(monkeypatch) -> None:
    """Move the board's clock past the TTL window: the lease has died by now.

    The TTL is a setting and stays a window; `core.dtime.now` is the board's one
    time source — `now_text`, `expired` and `older_than` all read it — so a jump of
    one TTL plus a minute is what docs/03's definition of a dead lease asks for:
    `now` moved past `lease_expires_at`, rather than a minute of sleeping. Call it
    after the claim, never before: the window is measured from the claim, and jumps
    compose, so aging again after a re-claim buries that lease too.
    """

    real = dtime.now
    monkeypatch.setattr(
        dtime,
        "now",
        lambda: real() + timedelta(minutes=LEASE_TTL_MIN + 1),
    )


def _ready_card(call, key: str) -> None:
    """A project, a card and the moves that make a claim legal (docs/02)."""

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", "a leased card"],
        ["card", "move", key, "--to", "refinement", "--actor", "llipox", "--reason", "spec"],
        ["card", "move", key, "--to", "ready", "--actor", "llipox", "--reason", "shaped"],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"the board refused a legal step: {err}"


def _agent(call, name: str, level: int = 1) -> None:
    """An agent of this test's board — a lease holder the house can mark offline."""

    code, _body, err = call(
        ["agent", "add", name, "--project", "kaban", "--level", str(level)]
    )
    assert code == 0, f"the board refused the agent: {err}"


def _claim(call, key: str, actor: str) -> str:
    """The lease the house is about to bury: its attempt id."""

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim: {err}"
    return str(body["attempt"])


async def _audits(card_ref: str) -> list[tuple[str, dict]]:
    """Every event this card owns, with its payload: the sweep is audited, not implied."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return [(row.type, row.payload) for row in await feed(conn, card_id=card.id)]


async def _card(card_ref: str) -> dict:
    """The exact card: stage, the assignee mirror, the level that may work it."""

    async with readonly() as conn:
        return await raw(conn, card_ref=card_ref)


async def _rows(card_ref: str) -> list[tuple[str, str, str]]:
    """This card's attempt rows as (id, status, expiry stamp), newest first."""

    async with readonly() as conn:
        return [
            (row.id, row.status, row.lease_expires_at)
            for row in await history(conn, card_ref=card_ref)
        ]


async def _columns(card_ref: str) -> list[tuple[str | None, str | None, str | None]]:
    """This card's attempt rows as (status, failure_class, summary), newest first.

    These are the `attempts` columns, not the feed: docs/04 says `get_card` renders its
    "Previous attempts" section from them, and docs/06 `get_attempts` hands them over, so
    this is what the next attempt actually reads.
    """

    async with readonly() as conn:
        return [
            (row.status, row.failure_class, row.summary)
            for row in await history(conn, card_ref=card_ref)
        ]


async def _dead(card_ref: str) -> list[str]:
    """The leases this card holds that have died but were not yet swept."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return [row.id for row in await dead_leases(conn) if row.card_id == card.id]


async def _status(name: str) -> str:
    """An agent's own status: the house marks it offline when its lease dies."""

    async with readonly() as conn:
        who = await actor_of(conn, name)
        agent = await find_agent(conn, who.id)
    assert agent is not None, f"actor {name} has no agent row to carry a status"
    return agent.status


def test_the_sweep_files_the_timeout_debrief_itself(monkeypatch, call) -> None:
    """docs/02's env row: the house writes the debrief no agent filed.

    The lease is dead but never swept, so the sweep is the only closure there is —
    and the summary is `guidance.timeout_debrief`, the settings key docs/02 says the
    server writes on its own, not a sentence the module invented.
    """

    _sweep_once(monkeypatch)
    _ready_card(call, "KBN-1")
    _agent(call, "worker")
    attempt = _claim(call, "KBN-1", "worker")
    _lease_expiry(monkeypatch)
    assert asyncio.run(_dead("KBN-1")) == [attempt], "the lease is dead, unswept"
    asyncio.run(housekeeping())
    assert [(row_id, status) for row_id, status, _ in asyncio.run(_rows("KBN-1"))] == [
        (attempt, "expired")
    ], "the claim made one row, and the sweep closed it as expired"
    audits = asyncio.run(_audits("KBN-1"))
    closed = [payload for name, payload in audits if name == "attempt.expired"]
    debriefs = [payload for name, payload in audits if name == "attempt.debriefed"]
    assert len(closed) == 1, "the sweep closed the lease once, not twice"
    assert closed[0]["auto"] is True, "the audit says the house closed it"
    assert len(debriefs) == 1, "the sweep filed one auto debrief, no more"
    assert debriefs[0]["failure_class"] == FAILURE_CLASS_TIMEOUT, "docs/02's class for a dead lease"
    assert debriefs[0]["summary"] == Guidance().timeout_debrief, "the text comes from settings"
    assert debriefs[0]["auto"] is True, "the debrief is the house's, not a session's"
    card = asyncio.run(_card("KBN-1"))
    assert card["stage"] == "ready", "the card went back to ready, not somewhere else"
    assert card["assignee_actor_id"] is None, "the assignee mirror was cleared"
    assert asyncio.run(_status("worker")) == "offline", "the holder is marked offline"


def test_the_next_attempt_reads_the_swept_debrief_off_the_columns(monkeypatch, call) -> None:
    """KBN-67: the swept debrief sits on the row, and the board's own reads answer it.

    The lease dies, the tick sweeps it, and then the next session's two reads are asked —
    `card show --payload` (docs/06 `get_card`, whose "Previous attempts" section docs/04
    says is rendered from the `attempts` columns) and `attempt history --card`
    (`get_attempts`). A test that read only the event feed would re-implement the bug this
    card fixes: the feed said `timeout` all along while the row said nothing, so the
    attempt after a swept death could not see that it had already been tried. `outcome`
    stays NULL exactly as docs/03-notes excuses it, and the feed rows stay: they are the
    copy of the fact, never its replacement.
    """

    _sweep_once(monkeypatch)
    _ready_card(call, "KBN-1")
    _agent(call, "worker")
    attempt = _claim(call, "KBN-1", "worker")
    _lease_expiry(monkeypatch)
    assert asyncio.run(_dead("KBN-1")) == [attempt], "the lease is dead, unswept"
    asyncio.run(housekeeping())

    assert asyncio.run(_columns("KBN-1")) == [
        ("expired", FAILURE_CLASS_TIMEOUT, Guidance().timeout_debrief)
    ], "the row carries the class and the summary the sweep claimed, whole"

    code, answer, err = call(["card", "show", "KBN-1", "--payload"])
    assert code == 0, f"the board refused its own card read: {err}"
    text = str(answer["payload"])
    assert "PREVIOUS ATTEMPTS (latest first):" in text, (
        "the swept attempt is invisible to the card the next session claims"
    )
    assert f"[timeout] {Guidance().timeout_debrief}" in text, (
        f"the section renders something other than the row's own columns: {text}"
    )

    code, rows, err = call(["attempt", "history", "--card", "KBN-1"])
    assert code == 0, f"the terminal refused its own history: {err}"
    assert rows[0]["attempt"] == attempt, "the swept row is the history's newest entry"
    assert rows[0]["status"] == "expired", "the row's life is the sweep's closure"
    assert rows[0]["failure_class"] == FAILURE_CLASS_TIMEOUT, (
        "`get_attempts` answers the class off the row, not off the feed"
    )
    assert rows[0]["outcome"] is None, "docs/03-notes excuses `outcome` on a swept row, and only it"

    audits = asyncio.run(_audits("KBN-1"))
    types = [name for name, _ in audits]
    debriefs = [payload for name, payload in audits if name == "attempt.debriefed"]
    assert types.count("attempt.expired") == 1 and len(debriefs) == 1, (
        "one closure and one feed copy, after the columns gained the fact"
    )
    assert (debriefs[0]["failure_class"], debriefs[0]["summary"]) == (
        FAILURE_CLASS_TIMEOUT,
        Guidance().timeout_debrief,
    ), "the feed copy says what the columns say rather than replacing them"


def test_the_swept_summary_is_never_a_shortened_copy() -> None:
    """The text the sweep writes fits the cap a filed debrief is refused at.

    `post_debrief` measures `summary` against `limits.debrief_summary_tokens` and refuses
    a longer one (docs/04 rule 4: caps refuse, they never truncate). The sweep has no
    caller to refuse — a housekeeping tick that found its own `guidance.timeout_debrief`
    over that cap would be the one place a silently shortened debrief could reach
    `attempts.summary`, which is the column the card read now renders. This pin is about
    the two settings, so both are read and no length is typed here.
    """

    settings = resolve_project_settings()
    measured = count_tokens(settings.guidance.timeout_debrief)
    assert measured <= settings.limits.debrief_summary_tokens, (
        f"`guidance.timeout_debrief` measures {measured} tokens against "
        f"`limits.debrief_summary_tokens` = {settings.limits.debrief_summary_tokens}, so the "
        "sweep would be writing a summary the filed-debrief path refuses"
    )


def test_the_card_is_claimable_again_after_the_house_closed_it(monkeypatch, call) -> None:
    """A dead lease leaves no card stranded: the next claimant gets a fresh row."""

    _sweep_once(monkeypatch)
    _ready_card(call, "KBN-1")
    _agent(call, "worker")
    first = _claim(call, "KBN-1", "worker")
    _lease_expiry(monkeypatch)
    asyncio.run(housekeeping())
    _agent(call, "next")
    second = _claim(call, "KBN-1", "next")
    swept = asyncio.run(_rows("KBN-1"))
    assert [(row_id, status) for row_id, status, _ in swept] == [
        (second, "leased"),
        (first, "expired"),
    ], "one live lease over one audited death"
    assert swept[0][2] > swept[1][2], "the new lease carries its own window, not a copy"
    card = asyncio.run(_card("KBN-1"))
    assert card["stage"] == "in_progress", "the new claim owns the stage again"
    assert card["assignee_actor_id"] is not None, "the mirror names the new holder"


def test_a_dead_lease_refuses_a_renewal(monkeypatch, call, refusal_code) -> None:
    """docs/05: expiry is a closure, not something a heartbeat can undo."""

    _sweep_once(monkeypatch)
    _ready_card(call, "KBN-1")
    _agent(call, "worker")
    attempt = _claim(call, "KBN-1", "worker")
    _lease_expiry(monkeypatch)
    asyncio.run(housekeeping())
    code, _body, err = call(
        ["attempt", "heartbeat", "--project", "kaban", "--actor", "worker", "--attempt", attempt]
    )
    assert code != 0, "a closed lease answered as if it were still live"
    assert refusal_code(err) == STALE_LEASE, "the renewal refusal is the named one"
    assert asyncio.run(_rows("KBN-1"))[0][1] == "expired", "the refusal left the row closed"


def test_the_house_counts_its_timeouts_toward_the_budget(monkeypatch, call, refusal_code) -> None:
    """docs/02-attempt-budget: a card the house closed twice at one level escalates.

    The budget counts failures whoever wrote them, so two sweeps on the same card
    raise `min_level` and the agent that was working it can no longer claim it — the
    level gate answers `LEVEL_REQUIRED`, which is the escalation's visible consequence.
    """

    _sweep_once(monkeypatch)
    _ready_card(call, "KBN-1")
    _agent(call, "worker")
    for _ in range(2):
        _claim(call, "KBN-1", "worker")
        _lease_expiry(monkeypatch)
        asyncio.run(housekeeping())
    assert [status for _, status, _ in asyncio.run(_rows("KBN-1"))] == ["expired", "expired"], (
        "the house closed both leases"
    )
    escalated = [
        payload for name, payload in asyncio.run(_audits("KBN-1")) if name == "card.escalated"
    ]
    assert len(escalated) == 1, "the budget was reached once, and escalated once"
    assert escalated[0]["failures"] == 2, "the house's own timeouts are what counted"
    card = asyncio.run(_card("KBN-1"))
    assert card["min_level"] == escalated[0]["to_level"], "the card now asks for the higher level"
    code, _body, err = call(["attempt", "claim", "KBN-1", "--actor", "worker"])
    assert code != 0, "the level that just got closed could claim again"
    assert refusal_code(err) == LEVEL_REQUIRED, "the gate names the level it needs"
