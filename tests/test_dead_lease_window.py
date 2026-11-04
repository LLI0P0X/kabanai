"""KBN-66: a lease that died **before the sweep** is a real state, and the board already answers it.

docs/03-notes defines a lease as live iff `status='leased' AND lease_expires_at > now`, and
`attempts.repo.dead_leases` selects rows whose `status` is still `leased`. Between those two facts
sits a window the docs never named: the stamp has passed and **nothing has flipped the row yet**,
because the thing that flips it is the server's own tick (`housekeeping.tick_s`) — so the window
lasts exactly as long as the server is down. `tests/test_lease_expiry.py` owns the moment *after*
the sweep and is untouched by this card; this file owns the moment before it.

That gap made two doc passages contradict each other (the card's owner ruling, and the reason the
docs edit is legitimacy 2): docs/06 Conventions said "a call about a dead lease answers
`STALE_LEASE`, never a renewal", read as if it covered the close as well, while docs/02's routing
table and the sweep's own predicate both need a late report to land. What the code does, and what
docs/02, docs/05 and docs/06 now state, is that the sentence is about **renewals and about leaving
`in_progress`**, and that a close is neither:

* **`claim`** reads only a *live* lease, so a dead-and-unswept row is invisible to the lease guard
  and the claim falls to the stage guard: `ILLEGAL_MOVE` naming the card and `in_progress`, and
  **never** `ALREADY_CLAIMED`, whose `details` name a holder and an expiry a caller could wait on
  when there is nothing left to wait for. The producer's own re-claim is refused the same way: the
  idempotent re-claim docs/06 promises is a **live** lease's answer, and this window builds no
  claim path back in (the ruling's third point).
* **`heartbeat`** answers `STALE_LEASE` for its producer — the renewal is what dies, not the
  attempt — and `NOT_LEASE_HOLDER` for anyone else, because the bearer check runs ahead of the
  expiry ask. The refused refresh changes nothing: the stamp stands where the claim left it.
* **`complete_attempt` and `post_debrief`** ask the row's `status` and never read
  `lease_expires_at`, so the producer's late report closes with **its own** `outcome` and
  **its own** `failure_class`. No synthetic `timeout` answers a report that named a class
  someone saw, and the card moves by docs/02's last-attempt fallback, attributed to the
  producer.
* **`move_stage`** falls back to the actor of the last recorded attempt; a stranger is answered
  `NOT_LEASE_HOLDER` naming that actor (`STALE_LEASE` stays the answer a *live* foreign lease
  gets), and the producer's own move is refused only by the destination gates.
* **hand `release`** asks the row's `status`, not its liveness: a human still abandons the row, the
  card goes back to `ready`, the assignee mirror clears, the producer goes idle, and the move is the
  producer's — which is why it passes docs/02's ownership guard instead of slipping past it.
  **This verb has no door in this build** — `attempts.service.release` is reached by the terminal
  (and the human-side router), and no MCP tool exists for it — so one pin here reads the door's own
  tool list and records that absence rather than pretending parity.

The window's arithmetic is pinned too (docs/05, and the card's fifth acceptance item): because
`dead_leases` reads only `status='leased'` rows, an attempt that a late close completed, a late
debrief failed, or a hand release abandoned is **never swept** — so one closure and one budget count
per attempt, and housekeeping running twice proves the point rather than asserting it.

Caps, TTLs and ticks are settings (`KABANAI_LEASE__AGENT_TTL_MIN`, `KABANAI_HOUSEKEEPING__TICK_S`),
never literals here; the clock is moved through the board's one time source (`core.dtime.now`),
after the claim, exactly as `tests/test_lease_expiry.py` does; and the moment-2 precondition is
**read**, not assumed: every test asserts the row is in `dead_leases` before it asks the board a
question about it. Both doors run against one board per test — the MCP door through
`Door()` + `streamable_http_client`, the terminal through the `call` fixture — and where both doors
answer, their bodies are compared **to each other**, never to wording copied out of the docs. Every
test is synchronous: the CLI verbs own their event loop, so door and service calls are wrapped, not
awaited. What this file deliberately does **not** pin: any new refusal at the close (the ruling
refused one, and none was built), a `details` body on the claim refusal (docs/10 open question 5),
anything about the moment *after* the sweep (owned by `tests/test_lease_expiry.py`), and the
`claim`-path re-opening that this window deliberately lacks.
"""

import asyncio
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx2
import kabanai.core.dtime as dtime
from kabanai.core.config import resolve_project_settings, resolve_system_settings
from kabanai.core.db import readonly
from kabanai.core.errors import (
    ALREADY_CLAIMED,
    ILLEGAL_MOVE,
    NOT_LEASE_HOLDER,
    STALE_LEASE,
)
from kabanai.events.bus import feed
from kabanai.main import housekeeping
from kabanai.mcp import Door
from kabanai.modules.actors.repo import find_agent
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.models import AttemptRow
from kabanai.modules.attempts.repo import dead_leases
from kabanai.modules.attempts.service import FAILURE_CLASS_TIMEOUT, failures_at_level, history
from kabanai.modules.cards.service import find_card, raw
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

#: The project these tests build on: the one the `played` fixture owns.
_PROJECT = "kaban"

#: The lease window these tests cross, as a named setting and not as a number a service invented.
#: One minute is the shortest window the claim's own entry gate still calls live (docs/02: `ready
#: -> in_progress` needs the mover's live lease), so a claim can open a lease that later dies.
_TTL_MIN = 1

#: A board in the window: a short TTL and **no** housekeeping hook, because the whole subject of
#: these pins is the state where the sweep has not run. The sweep-once tick (`tick_s` of zero,
#: docs/09's documented test hook) belongs only to the one test that runs the sweep.
_WINDOW = {"KABANAI_LEASE__AGENT_TTL_MIN": str(_TTL_MIN)}
_SWEEP = {**_WINDOW, "KABANAI_HOUSEKEEPING__TICK_S": "0"}

#: The verification report a close files, matching the one command every card here declares.
_HONEST = [{"cmd": "uv run pytest -q", "ok": True, "output_ref": "pytest: 41 passed"}]

#: docs/03's `attempts.pointers` column, in a shape this build stores as sent.
_POINTERS = {
    "branch": "kaban/KBN-66-lease-window-contract",
    "commits": ["b9969e6"],
    "transcript": "runs/KBN-66/transcript.jsonl",
}

#: A failure a session saw for a reason, which is exactly the fact a sweep cannot invent.
_SUMMARY = "the gate died on a missing dependency, so the card needs a fix before anyone retries it"


# ------------------------------------------------------------------ the door side


async def _wire(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None, str]:
    """One tool call over the wire, keeping all three halves of the answer.

    `is_error` and `structured_content` alone cannot tell a board refusal from the SDK's own
    argument answer; only the text says which one spoke. The door is built per call, the bearer is
    carried as the door carries it, and the actor is never an argument.
    """

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {token}"},
    )
    async with door.manager.run(), Client(
        streamable_http_client(f"{origin}{door.path}", http_client=http),
        raise_exceptions=True,
    ) as client:
        answer = await client.call_tool(tool, arguments)
    content = None if answer.structured_content is None else dict(answer.structured_content)
    text = "".join(block.text for block in answer.content if isinstance(block, TextContent))
    return bool(answer.is_error), content, text


def _ask(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None, str]:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _call(token: str, tool: str, arguments: dict) -> dict:
    """An ask this door is expected to answer: its body, with a loud fail otherwise."""

    _is_error, content, text = _ask(token, tool, arguments)
    assert content is not None, f"the door answered `{tool}` with no body at all: {text}"
    assert "error" not in content, f"the door refused an ask it should answer: {content}"
    return content


def _door_error(token: str, tool: str, arguments: dict) -> dict:
    """The `error` body a door call answered, with its shape checked on the way out."""

    is_error, content, text = _ask(token, tool, arguments)
    assert content is not None, (
        f"the door answered `{tool}` with no refusal body at all: is_error={is_error} {text}"
    )
    assert "error" in content, f"the door answered success where a refusal was due: {content}"
    return _shape(dict(content["error"]))


def _shape(body: dict) -> dict:
    """A refusal body carries the transport's names and no rows of its own."""

    assert set(body) <= {"code", "message", "legal", "details"}, (
        f"a refusal body answered other keys: {body}"
    )
    return body


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err, f"the terminal leaked a traceback:\n{err}"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return _shape(dict(body["error"]))


async def _tools(token: str) -> list[str]:
    """Every tool this door advertises, by name — read from the door, not from a list in a test."""

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {token}"},
    )
    async with door.manager.run(), Client(
        streamable_http_client(f"{origin}{door.path}", http_client=http),
        raise_exceptions=True,
    ) as client:
        listing = await client.list_tools()
    return sorted(entry.name for entry in listing.tools)


# ------------------------------------------------------------------ the board side


def _window(monkeypatch, sweep: bool = False) -> None:
    """A one-minute lease window; `sweep=True` also arms the sweep-once tick for one call."""

    for name, value in (_SWEEP if sweep else _WINDOW).items():
        monkeypatch.setenv(name, value)


def _lease_died(monkeypatch) -> None:
    """Move the board's clock past the window, so the lease is dead and — unswept — still `leased`.

    `core.dtime.now` is the board's one time source, and `expired`/`now_text` read it, which is how
    `live_lease` stops seeing the row while `dead_leases` still does: the exact state these pins
    stand in. Called **after** the claim, because the window is measured from the claim.
    """

    real = dtime.now
    monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=_TTL_MIN + 1))


def _agent(call: Callable, name: str, level: int) -> tuple[str, str]:
    """A level-`level` agent of this board: its name and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", _PROJECT, "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", _PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return name, str(body["token"])


def _card(call: Callable, title: str) -> str:
    """A `ready` card in `kaban` declaring one verification command, ready to be claimed."""

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            _PROJECT,
            "--actor",
            "llipox",
            "--title",
            title,
            "--verification",
            "uv run pytest -q|the card's own check",
        ]
    )
    assert code == 0, f"the board refused the card: {err}"
    key = str(body["key"])
    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"
    return key


def _claim(call: Callable, key: str, actor: str) -> str:
    """A lease opened at the terminal: its attempt id."""

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the terminal refused the claim: {err}"
    return str(body["attempt"])


def _claim_door(token: str, key: str) -> str:
    """A lease opened at the door: its attempt id."""

    answer = _call(token, "claim_task", {"card_key": key})
    assert answer.get("stage") == "in_progress", f"the card could not be claimed: {answer}"
    attempt = str(answer["attempt"])
    assert attempt, "the claim answered no attempt id"
    return attempt


def _complete_door(token: str, attempt: str) -> dict:
    """An honest success report at the door, inside the window."""

    return _call(
        token,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": _HONEST,
            "pointers": _POINTERS,
            "usage": {"seconds": 900},
        },
    )


def _debrief_door(token: str, attempt: str, failure_class: str = "test_fail") -> dict:
    """A report of a failure the session saw, filed at the door inside the window."""

    return _call(
        token,
        "post_debrief",
        {
            "attempt_id": attempt,
            "failure_class": failure_class,
            "summary": _SUMMARY,
            "pointers": _POINTERS,
        },
    )


async def _dead(key: str) -> list[str]:
    """This card's dead-and-unswept leases, read from the sweep's **own** selector.

    The precondition every test in this file checks before it asks a question: the row is in
    `dead_leases` (so `lease_expires_at` has passed and `status` is still `leased`) while
    `live_lease` refuses to see it.
    """

    async with readonly() as conn:
        card = await find_card(conn, key)
        return [row.id for row in await dead_leases(conn) if row.card_id == card.id]


async def _attempts(key: str) -> list[AttemptRow]:
    """This card's attempt rows, newest first, with the columns the verbs write."""

    async with readonly() as conn:
        return list(await history(conn, card_ref=key))


async def _audits(key: str) -> list[Any]:
    """Every event this card owns: type, the actor the row attributes it to, and its payload."""

    async with readonly() as conn:
        card = await find_card(conn, key)
        return list(await feed(conn, card_id=card.id))


async def _card_row(key: str) -> dict:
    """The exact card: its stage and its assignee mirror."""

    async with readonly() as conn:
        return await raw(conn, card_ref=key)


async def _failures(key: str, level: int) -> int:
    """The budget's own count for one level, read from the function the escalation
    derives from."""

    async with readonly() as conn:
        card = await find_card(conn, key)
        return await failures_at_level(conn, card_id=card.id, level=level)


async def _who(name: str) -> tuple[str, str | None]:
    """An actor's id and, for an agent, its own status column."""

    async with readonly() as conn:
        actor = await actor_of(conn, name)
        agent = await find_agent(conn, actor.id)
    return actor.id, None if agent is None else agent.status


# ------------------------------------------------------------------ the pins


def test_a_late_close_at_the_door_lands_inside_the_unswept_window(
    played, call, monkeypatch
) -> None:
    """The producer's own success report closes its dead-and-unswept attempt, and nothing sweeps it.

    docs/06's narrowed sentence and the `complete_attempt` row: the close asks the attempt
    row's `status` and never reads `lease_expires_at`. So the row closes as `completed` with
    `outcome=success` and **no** `failure_class`, the feed carries the producer's
    `attempt.completed` and neither an `attempt.expired` row nor a `timeout` debrief, and the
    close alone is not a stage move — the card stays `in_progress` until its producer asks
    for the next stage.
    """

    _window(monkeypatch)
    key = _card(call, "a lease that died while its worker kept working")
    _worker, token = _agent(call, "worker", 1)
    attempt = _claim_door(token, key)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(key)) == [attempt], "the moment these pins stand in: dead, unswept"

    answer = _complete_door(token, attempt)
    assert answer["status"] == "completed", f"the close did not close its row: {answer}"
    assert answer["outcome"] == "success", f"the close lost the verdict it was told: {answer}"

    rows = asyncio.run(_attempts(key))
    assert [(row.id, row.status, row.outcome, row.failure_class) for row in rows] == [
        (attempt, "completed", "success", None)
    ], "the report's own verdict, and no failure class the sweep would have invented"
    assert rows[0].ended_at, "the row is closed, and says when"
    assert rows[0].lease_expires_at, "the dead stamp stays on the row as the claim left it"

    audits = asyncio.run(_audits(key))
    types = [event.type for event in audits]
    assert types.count("attempt.completed") == 1, "the producer closed it once"
    assert "attempt.expired" not in types, "nothing swept a row that was closed before the sweep"
    assert "attempt.debriefed" not in types, (
        "no auto debrief of any class, least of all the sweep's `timeout`"
    )
    closed = next(event for event in audits if event.type == "attempt.completed")
    assert closed.payload["outcome"] == "success", "the feed copy carries the reported verdict"
    assert closed.payload["card_stage"] == "in_progress", (
        "the close is not a stage move: the card is where the claim left it"
    )
    assert asyncio.run(_card_row(key))["stage"] == "in_progress", "and the row agrees"


def test_both_doors_close_a_dead_lease_s_attempt_the_same_way(
    played, call, monkeypatch
) -> None:
    """The door and the terminal file the same late report and answer the **same body**.

    One board, two cards, two agents: one close through the MCP tool `complete_attempt`, one
    through `kabanai attempt complete`, both after the lease died and before any sweep ran.
    The two bodies are compared **to each other** — same keys, same status, same outcome —
    because doors that disagree about a close is drift this board cannot see afterwards; and
    neither card moved, since a close is not a stage move at either door.
    """

    _window(monkeypatch)
    by_door = _card(call, "a late close reported over MCP")
    by_terminal = _card(call, "the same late close reported from the terminal")
    _first, token = _agent(call, "first", 1)
    second, _token = _agent(call, "second", 1)
    late = _claim_door(token, by_door)
    quiet = _claim(call, by_terminal, second)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(by_door)) == [late], "both leases dead and unswept"
    assert asyncio.run(_dead(by_terminal)) == [quiet], "before either door is asked to close"

    door_body = _complete_door(token, late)
    code, term_body, err = call(
        [
            "attempt",
            "complete",
            quiet,
            "--outcome",
            "success",
            "--verification",
            "uv run pytest -q|ok|pytest: 41 passed",
            "--pointers-json",
            json.dumps(_POINTERS),
        ]
    )
    assert code == 0, f"the terminal refused a late close: {err}"

    assert door_body == {"attempt": late, "status": "completed", "outcome": "success"}, door_body
    assert term_body == {"attempt": quiet, "status": "completed", "outcome": "success"}, term_body
    assert set(door_body) == set(term_body), (
        f"the two doors answered a close with different keys: {door_body} vs {term_body}"
    )

    for key, attempt in ((by_door, late), (by_terminal, quiet)):
        rows = asyncio.run(_attempts(key))
        assert [(row.id, row.status, row.outcome, row.failure_class) for row in rows] == [
            (attempt, "completed", "success", None)
        ], f"one verdict, written the same way at both doors: {key}"
        assert asyncio.run(_card_row(key))["stage"] == "in_progress", (
            f"the close did not move {key}: a close is not a stage move"
        )
        audits = asyncio.run(_audits(key))
        types = [event.type for event in audits]
        assert types.count("attempt.completed") == 1, f"{key} closed exactly once"
        assert "attempt.expired" not in types, f"nothing swept {key}"


def test_a_late_debrief_routes_the_card_by_the_last_attempt_fallback(
    played, call, monkeypatch
) -> None:
    """docs/02's routing table, working as written: a late debrief moves its own card.

    `post_debrief` asks the row's `status` and never asks whether the lease is live, so a
    `test_fail` report filed inside the window closes the row as `failed` with **its author's**
    class and sends the card to `ready` — the move attributed to the producer, which is exactly
    the docs/02 last-attempt fallback rather than a privilege this verb was handed.
    """

    _window(monkeypatch)
    key = _card(call, "a worker whose lease died and who came back to report")
    worker, token = _agent(call, "worker", 1)
    attempt = _claim_door(token, key)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(key)) == [attempt], "dead and unswept when the report arrives"

    answer = _debrief_door(token, attempt)
    assert answer == {
        "attempt": attempt,
        "status": "failed",
        "outcome": "failure",
        "failure_class": "test_fail",
    }, "the debrief's own class, at the door, inside the window"

    rows = asyncio.run(_attempts(key))
    assert rows[0].failure_class != FAILURE_CLASS_TIMEOUT, "no made-up class on a seen failure"
    assert rows[0].summary == _SUMMARY, "the summary the session wrote, not a settings string"

    card = asyncio.run(_card_row(key))
    assert card["stage"] == "ready", (
        "docs/02's routing table, not a card stranded in the stage it died in"
    )

    audits = asyncio.run(_audits(key))
    types = [event.type for event in audits]
    assert "attempt.expired" not in types, "the sweep never spoke here"
    debriefs = [event for event in audits if event.type == "attempt.debriefed"]
    assert len(debriefs) == 1, "one debrief, and it is the producer's"
    assert debriefs[0].payload["failure_class"] == "test_fail"
    assert debriefs[0].payload["summary"] == _SUMMARY
    producer_id, _status = asyncio.run(_who(worker))
    assert debriefs[0].actor_id == producer_id, "the report is attributed to the producer"
    moves = [
        event
        for event in audits
        if event.type == "card.moved"
        and event.payload["from_stage"] == "in_progress"
        and event.payload["to_stage"] == "ready"
    ]
    assert len(moves) == 1, "the routing moved the card once, out of the stage it died in"
    assert moves[0].payload["reason"] == "debrief routed as test_fail"
    assert moves[0].actor_id == producer_id, (
        "docs/02's fallback: the move is credited to the last attempt's actor"
    )


def test_a_dead_lease_never_opens_the_card_it_held_to_any_caller(
    played, call, monkeypatch, refusal_code
) -> None:
    """`claim` in the window answers `ILLEGAL_MOVE` naming `in_progress`, never `ALREADY_CLAIMED`.

    The claim's lease guard reads only a **live** lease (03-notes), so a dead-and-unswept row is
    invisible to it and the claim falls to the stage guard. That is why this card builds no
    claim path into the window: the refusal is the honest one. The producer's own re-claim
    answers the same body — the idempotent re-claim docs/06 promises belongs to a live lease,
    and a dead one does not
    come back by being asked twice.
    """

    _window(monkeypatch)
    key = _card(call, "a card two agents cannot take while its dead lease is unswept")
    _worker, token = _agent(call, "worker", 1)
    attempt = _claim_door(token, key)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(key)) == [attempt], "the window this refusal is about"
    _other, other_token = _agent(call, "other", 1)

    door = _door_error(other_token, "claim_task", {"card_key": key})
    assert door["code"] == ILLEGAL_MOVE, f"the window is not `ALREADY_CLAIMED`'s story: {door}"
    assert door["code"] != ALREADY_CLAIMED, (
        "a body naming a holder and an expiry to wait for would describe a lease that is gone"
    )
    assert key in door["message"] and "in_progress" in door["message"], (
        f"the refusal must name the card and the stage it is stuck in: {door}"
    )
    assert "details" not in door, "docs/10 open question 5: nothing more is asked of this body"

    code, _body, err = call(["attempt", "claim", key, "--actor", "other"])
    assert code != 0, "the terminal let a stranger claim a card with an unswept dead lease"
    terminal = _terminal_error(err)
    assert refusal_code(err) == ILLEGAL_MOVE and terminal["message"] == door["message"], (
        f"both doors answer this ask one way: door={door} terminal={terminal}"
    )

    own = _door_error(token, "claim_task", {"card_key": key})
    assert own["code"] == ILLEGAL_MOVE, (
        f"a dead lease is not revived by its own producer asking again: {own}"
    )

    assert asyncio.run(_dead(key)) == [attempt], "the refusals swept nothing"
    assert len(asyncio.run(_attempts(key))) == 1, "and opened no second attempt"
    assert asyncio.run(_card_row(key))["stage"] == "in_progress", "the card stays where it was"


def test_a_dead_lease_refuses_a_renewal_and_keeps_its_attempt_closeable(
    played, call, monkeypatch, refusal_code
) -> None:
    """`heartbeat` answers `STALE_LEASE` at both doors, and the refusal costs the row nothing.

    docs/06's narrowed sentence covers this ask: the renewal is what a dead lease refuses. The
    stamp stands where the claim left it, `attempt current` reports no lease, and the row is
    still `leased` and still in `dead_leases` — which is what keeps it its producer's to close
    and the sweep's to close later. A bearer that is not the producer is answered
    `NOT_LEASE_HOLDER` first, because the holder check runs ahead of the expiry ask.
    """

    _window(monkeypatch)
    key = _card(call, "a worker that came back and found its lease gone")
    worker, token = _agent(call, "worker", 1)
    attempt = _claim_door(token, key)
    _lease_died(monkeypatch)
    before = asyncio.run(_attempts(key))[0].lease_expires_at
    assert asyncio.run(_dead(key)) == [attempt], "the lease died and nothing swept it"

    door = _door_error(token, "heartbeat", {"attempt_id": attempt})
    assert door["code"] == STALE_LEASE, f"a dead lease is refused by name: {door}"
    assert door["details"]["lease_expires_at"] == before, (
        f"the refusal names the stamp that died: {door}"
    )

    code, _body, err = call(
        ["attempt", "heartbeat", "--project", _PROJECT, "--actor", worker, "--attempt", attempt]
    )
    assert code != 0, "the terminal renewed a dead lease"
    assert refusal_code(err) == STALE_LEASE, "and refuses it with the same code as the door"
    assert _terminal_error(err)["message"] == door["message"], "the same body at both doors"

    _other, other_token = _agent(call, "other", 1)
    stranger = _door_error(other_token, "heartbeat", {"attempt_id": attempt})
    assert stranger["code"] == NOT_LEASE_HOLDER, (
        f"a caller that never held the lease is not in a race with it: {stranger}"
    )

    rows = asyncio.run(_attempts(key))
    assert rows[0].status == "leased" and rows[0].lease_expires_at == before, (
        "every refused renewal left the row exactly as the claim left it"
    )
    assert asyncio.run(_dead(key)) == [attempt], "still dead, still unswept, still closeable"
    code, body, err = call(["attempt", "current", "--project", _PROJECT, "--actor", worker])
    assert code == 0, f"`attempt current` refused to answer: {err}"
    assert body.get("lease") is None, f"no live lease is reported for a dead one: {body}"


def test_a_stranger_cannot_move_a_dead_lease_s_card_and_its_producer_can(
    played, call, monkeypatch, refusal_code
) -> None:
    """docs/02's last-attempt fallback at both doors: the producer owns the card, not the sweep.

    With no live lease — a died-and-unswept one included — a move out of `in_progress` belongs
    to the actor of the last recorded attempt. A stranger is answered `NOT_LEASE_HOLDER` naming
    that actor, and **not** `STALE_LEASE`, which is the answer a *live* foreign lease gets. The
    producer's own move then lands, which is the whole reason a stranded card is not stranded.
    """

    _window(monkeypatch)
    key = _card(call, "a card its dead lease cannot hand to a second agent")
    worker, token = _agent(call, "worker", 1)
    attempt = _claim_door(token, key)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(key)) == [attempt], "no live lease, and no sweep yet"
    _other, other_token = _agent(call, "other", 1)
    producer_id, _status = asyncio.run(_who(worker))

    door = _door_error(
        other_token, "move_stage", {"card_key": key, "to": "ready", "reason": "mine now"}
    )
    assert door["code"] == NOT_LEASE_HOLDER, f"the fallback names who owns the card: {door}"
    assert door["code"] != STALE_LEASE, (
        "`STALE_LEASE` here would describe a live lease nobody holds"
    )
    assert producer_id in door["message"], f"the refusal points at the last attempt's actor: {door}"
    assert door["details"] == {"lease_actor_id": None}, f"and says there is no live lease: {door}"

    code, _body, err = call(
        ["card", "move", key, "--to", "ready", "--actor", "other", "--reason", "mine"]
    )
    assert code != 0, "the terminal let a stranger move the card"
    terminal = _terminal_error(err)
    assert refusal_code(err) == NOT_LEASE_HOLDER and terminal["message"] == door["message"], (
        f"both doors answer one way: door={door} terminal={terminal}"
    )

    moved = _call(
        token, "move_stage", {"card_key": key, "to": "ready", "reason": "walking it back myself"}
    )
    assert moved["stage"] == "ready", f"the producer still owns its own move: {moved}"
    assert asyncio.run(_card_row(key))["stage"] == "ready", "and the card agrees"
    assert asyncio.run(_dead(key)) == [attempt], (
        "the move left the row `leased`: the sweep is still the only thing that can close it"
    )


def test_a_human_release_in_the_window_still_abandons_the_row_and_frees_the_card(
    played, call, monkeypatch
) -> None:
    """The human verb asks the row's `status`, not the lease's life — and has no door in this build.

    `release` refuses only a row that is already closed, so a hand release inside the window
    abandons the attempt, returns the card to `ready`, clears the assignee mirror, marks the
    producer idle, and credits its `card.moved` row to the producer rather than to the human who
    typed it. The card is claimable by a fresh agent afterwards, which is the proof that the card
    was freed and not merely unlocked. The absence of an MCP release tool is **read from the
    door's own tool list**, so the pin records the state of the doors rather than parity.
    """

    _window(monkeypatch)
    key = _card(call, "a card a human lets go while its lease lies unswept")
    worker, token = _agent(call, "worker", 1)
    attempt = _claim_door(token, key)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(key)) == [attempt], "the window a human can close by hand"

    names = asyncio.run(_tools(token))
    assert names, "the door answered no tool list at all"
    assert not any("release" in name for name in names), (
        f"a release door would need ruling, not a test: {names}"
    )

    code, body, err = call(
        ["attempt", "release", attempt, "--actor", "llipox", "--reason", "the session is gone"]
    )
    assert code == 0, f"a human could not release an unswept dead lease: {err}"
    assert body == {"attempt": attempt, "status": "abandoned"}, "the row is abandoned by hand"

    rows = asyncio.run(_attempts(key))
    assert rows[0].status == "abandoned" and rows[0].ended_at, "closed, and it says when"
    assert asyncio.run(_dead(key)) == [], "the sweep's own selector has already let this row go"

    card = asyncio.run(_card_row(key))
    assert card["stage"] == "ready", "the card is back in the queue"
    assert card["assignee_actor_id"] is None, "and the mirror was cleared"

    audits = asyncio.run(_audits(key))
    released = [event for event in audits if event.type == "attempt.released"]
    assert len(released) == 1 and released[0].payload["reason"] == "the session is gone"
    producer_id, _status = asyncio.run(_who(worker))
    moves = [
        event
        for event in audits
        if event.type == "card.moved"
        and event.payload["from_stage"] == "in_progress"
        and event.payload["to_stage"] == "ready"
    ]
    assert len(moves) == 1, "the hand release moved the card exactly once"
    assert moves[0].actor_id == producer_id, (
        "docs/02's fallback again: the move belongs to the producer, who typed nothing"
    )
    assert asyncio.run(_who(worker))[1] == "idle", "the producer is marked idle by the release"

    _next, next_token = _agent(call, "fresh", 1)
    reopened = _claim_door(next_token, key)
    assert reopened != attempt, "a fresh claimant gets its own row"
    assert asyncio.run(_card_row(key))["stage"] == "in_progress", "and the card is really free"


def test_the_sweep_passes_by_a_row_a_late_verb_already_closed(played, call, monkeypatch) -> None:
    """One closure and one budget count per attempt: `dead_leases` reads `status='leased'` only.

    Two cards cross the same window on one board. One gets a late debrief from its producer; the
    other says nothing. The debrief-closed row is **already out of the sweep's selector** before any
    sweep runs — that is the whole arithmetic, and it is read from `dead_leases` itself — and
    housekeeping runs **twice** to show the second pass finds nothing either. After both passes the
    reported row keeps its own status and its own class with one debrief event and a budget
    count of one, while the silent row gets the sweep's closure, one `timeout` debrief and its
    `attempt.expired` row exactly once — and, since KBN-67, the class and the summary the sweep
    claims sit on that row's own columns as well, which is what the flipped pin below says.
    """

    _window(monkeypatch, sweep=True)
    reported = _card(call, "a card whose worker came back before the sweep")
    silent = _card(call, "a card whose worker never came back")
    _worker, token = _agent(call, "worker", 1)
    _other, other_token = _agent(call, "other", 1)
    late = _claim_door(token, reported)
    quiet = _claim_door(other_token, silent)
    _lease_died(monkeypatch)
    assert asyncio.run(_dead(silent)) == [quiet], "both leases dead, both unswept"

    _debrief_door(token, late)
    assert asyncio.run(_dead(reported)) == [], (
        "the sweep's selector already excludes a row its producer closed"
    )

    asyncio.run(housekeeping())
    asyncio.run(housekeeping())

    rows = asyncio.run(_attempts(reported))
    assert [(row.id, row.status, row.outcome, row.failure_class) for row in rows] == [
        (late, "failed", "failure", "test_fail")
    ], "the sweep neither reclosed the row nor replaced its class"
    assert asyncio.run(_card_row(reported))["stage"] == "ready", "routed by its own debrief"
    audits = asyncio.run(_audits(reported))
    types = [event.type for event in audits]
    assert "attempt.expired" not in types, "the sweep spoke about this card not at all"
    assert types.count("attempt.debriefed") == 1, "one debrief, and it is the producer's"
    assert asyncio.run(_failures(reported, 1)) == 1, "one budget count for one attempt"

    swept = asyncio.run(_attempts(silent))
    assert [(row.id, row.status) for row in swept] == [
        (quiet, "expired")
    ], "the silent row gets the closure the sweep owns"
    assert (
        swept[0].failure_class == FAILURE_CLASS_TIMEOUT
        and swept[0].summary == resolve_project_settings().guidance.timeout_debrief
        and swept[0].outcome is None
    ), (
        "KBN-67 flipped this pin from `observed, not endorsed` to the ruled behavior: the sweep "
        "writes its `timeout` class and its `guidance.timeout_debrief` summary **onto the row** "
        "it closes (docs/04's auto-debrief passage), so the next session reads the fact off the "
        "columns and the event rows stay the feed copy; `outcome` stays NULL, the one column "
        "docs/03-notes excuses for a swept row, and the budget count below is unchanged because "
        "docs/03's predicate reads `status` too"
    )
    quiet_audits = asyncio.run(_audits(silent))
    quiet_types = [event.type for event in quiet_audits]
    assert quiet_types.count("attempt.expired") == 1, "two sweeps, one closure"
    debriefs = [event for event in quiet_audits if event.type == "attempt.debriefed"]
    assert len(debriefs) == 1 and debriefs[0].payload["failure_class"] == FAILURE_CLASS_TIMEOUT, (
        "the one class silence permits, written once"
    )
    assert asyncio.run(_failures(silent, 1)) == 1, "and counted once"
