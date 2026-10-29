"""Two processes, one card, one lease (docs/05-pickup, docs/09-enforcement, KBN-5).

The promise is "two claimants racing for one `ready` card always produce exactly
one winner". docs/09 names the mechanism that has to carry it: the claim opens its
write transaction **immediately** (`BEGIN IMMEDIATE`) and re-reads the live-lease
guard *inside* that transaction, with SQLite's write lock already taken, "so
separate connections/processes cannot both read 'no lease'". A deferred
transaction takes that lock lazily — only when the first write arrives — so two
processes can both read "no live lease" and both insert an attempt row.

Nothing downstream catches that after the fact, and no index may stand in for the
guard: "at most one *live* lease per card" is not a unique constraint
(docs/09-enforcement) — a lease that died but has not been swept still carries
`status='leased'` until housekeeping flips it, so a second claimant's row would be
unique forever and both boards would read as legitimate work.

The race therefore does not happen in this file's body. One asyncio process would
share `core.locks`' per-card mutex and the server's one engine, so the pair of
transactions would be serialised by machinery the server already had, not by the
rule under test. It starts two *subprocesses*, each resolving its own actor,
opening its own SQLite connection and its own transaction, and it forces the
interleaving the rule forbids rather than hoping to hit it by luck: each claimant
reads the live-lease guard, leaves a marker, and waits for the other's marker
before it writes. The wait sits between the guard read and the insert — exactly
the window a deferred transaction leaves open.

The child wraps the guard read rather than reimplementing the claim: it patches the
name inside the *child's* copy of the service module, and the wrapper returns
whatever the real query returned, so it decides nothing about the outcome.
`GUARD_HANDOFF_S` bounds that wait. It is a harness bound, not a board rule: the
claimant that never sees the other's marker is the claimant SQLite blocked in front
of its transaction, and only a bound keeps that expected block from hanging the run.
The verdict does not depend on its length — a shorter wait only moves the loser's
guard read later, which is the same answer — but it has to stay **inside** the
store's own lock wait (`database.busy_timeout_ms`, docs/09), because past that the
loser stops waiting and answers `BUSY` (docs/06) instead of the `ALREADY_CLAIMED`
this file is about. So the bound is derived from the setting rather than written
here: a deployment that lowers the wait lowers this bound with it, and the test
keeps asking the same question at whatever the configured wait is.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from kabanai.core.db import busy_timeout_ms, readonly
from kabanai.events.bus import feed
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.repo import for_card, live_for, live_lease
from kabanai.modules.cards.service import find_card

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The share of the store's lock wait this harness is allowed to spend waiting for
#: the other claimant's guard read (see the docstring for why the wait has to be
#: inside that lock wait at all). The whole bound comes from the setting; this is
#: the only choice the harness makes about it.
HANDOFF_SHARE = 0.2

#: Bound on a child's wait for the other child's guard read — see the docstring.
#: `HANDOFF_SHARE` of `database.busy_timeout_ms`, which is 1 s at the shipped
#: default of 5000 ms (docs/09) — the same margin a hand-written "1.0" carried,
#: now moving with the setting instead of beside it.
GUARD_HANDOFF_S = f"{busy_timeout_ms() * HANDOFF_SHARE / 1000:.3f}"

#: The board's two racer names, and the marker slot each one leaves behind.
RACERS = (("racer-one", "1"), ("racer-two", "2"))

#: The driver one claimant runs, as its own process. Written to a file rather than
#: piped through `-c` so a failure shows a real traceback with real line numbers.
CHILD = '''\
# One claimant, one process: resolve the actor, open one transaction, claim.
#
# The guard read is wrapped so the wait sits between the read and the write: the
# wrapper returns whatever the real query returned and answers nothing itself.
#
# argv: <marker-dir> <slot> <rivals> <wait-s> <card-ref> <actor-name>

import asyncio
import json
import sys
import time
from pathlib import Path

from kabanai.core.db import transaction
from kabanai.core.errors import Rejected, refusal as render_refusal
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.attempts.service import claim as claim_attempt

MARKERS = Path(sys.argv[1])
SLOT = sys.argv[2]
RIVALS = int(sys.argv[3])
WAIT = float(sys.argv[4])
CARD = sys.argv[5]
ACTOR = sys.argv[6]

SERVICE = sys.modules["kabanai.modules.attempts.service"]
REAL_GUARD = SERVICE.live_lease


def others_have_read() -> bool:
    """Every other claimant has already read the guard on this card."""

    wanted = [MARKERS / f"guard-read-{other}" for other in range(1, RIVALS + 1)]
    return all(path.name != f"guard-read-{SLOT}" and path.exists() for path in wanted)


async def guarded_guard(conn, *, card_id):
    lease = await REAL_GUARD(conn, card_id=card_id)
    (MARKERS / f"guard-read-{SLOT}").write_text("read")
    deadline = time.monotonic() + WAIT
    while not others_have_read() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    return lease


SERVICE.live_lease = guarded_guard


async def drive() -> dict:
    async with transaction() as conn:
        who = await actor_of(conn, ACTOR)
        card, attempt = await claim_attempt(conn, card_ref=CARD, actor_id=who.id)
        return {
            "actor": who.name,
            "card_key": card.key,
            "attempt": attempt.id,
            "lease_expires_at": attempt.lease_expires_at,
        }


try:
    print(json.dumps(asyncio.run(drive())))
except Rejected as exc:
    print(json.dumps(render_refusal(exc)), file=sys.stderr)
    raise SystemExit(1)
'''


def _refusal_body(text: str) -> dict:
    """A refusal body as a dict, or `{}` when the answer was not a refusal body."""

    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return {}


def _report(answers: list[tuple[int, str, str]]) -> str:
    """Every claimant's exit code, stdout and stderr, for a failing assertion."""

    return "\n".join(f"exit {code}\nout {out!r}\nerr {err!r}" for code, out, err in answers)


async def _board_after_race(board: str, card_ref: str, racers: tuple[str, ...]) -> dict:
    """One read-only look at the board the race left behind."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        rows = await for_card(conn, card_id=card.id)
        held = {
            name: await live_for(conn, actor_id=(await actor_of(conn, name)).id)
            for name in racers
        }
        return {
            "stage": card.stage,
            "assignee": card.assignee_actor_id,
            "lease": await live_lease(conn, card_id=card.id),
            "attempt_ids": [row.id for row in rows],
            "audits": await feed(conn, card_id=card.id, type_in={"attempt.started"}),
            "held": {name: len(rows_held) for name, rows_held in held.items()},
        }


def test_two_processes_racing_for_one_card_answer_one_winner(board, call) -> None:
    """Exactly one leased attempt survives a cross-process race (docs/05-pickup).

    The loser answers `ALREADY_CLAIMED`, and docs/06 names what that body must
    carry: the holder's **name** and `expires_at` — "an id in that body would be a
    fact the caller cannot act on".
    """

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["agent", "add", "racer-one", "--project", "kaban", "--level", "2"],
        ["agent", "add", "racer-two", "--project", "kaban", "--level", "2"],
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", "one lease wins"],
        ["card", "move", "KBN-1", "--to", "refinement", "--actor", "llipox", "--reason", "walk"],
        ["card", "move", "KBN-1", "--to", "ready", "--actor", "llipox", "--reason", "walk"],
    ):
        code, _result, err = call(argv)
        assert code == 0, f"the board refused the setup walk: {err}"

    markers = Path(board).parent / "race-markers"
    markers.mkdir()
    driver = Path(board).parent / "claimant.py"
    driver.write_text(CHILD)

    racing = [
        subprocess.Popen(
            [
                sys.executable,
                str(driver),
                str(markers),
                slot,
                str(len(RACERS)),
                GUARD_HANDOFF_S,
                "KBN-1",
                name,
            ],
            env={**os.environ, "KABANAI_DB": board, "PYTHONPATH": f"{REPO_ROOT}/backend"},
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name, slot in RACERS
    ]
    answers = []
    for process in racing:
        out, err = process.communicate()
        answers.append((process.returncode, out, err))

    winners = [answer for answer in answers if answer[0] == 0]
    losers = [answer for answer in answers if answer[0] != 0]
    assert len(winners) == 1, (
        f"the race produced {len(winners)} winners and {len(losers)} refusals: {_report(answers)}"
    )
    assert len(losers) == 1, f"both claimants walked away with a lease: {_report(answers)}"

    (_code, out, _err), = winners
    winner = json.loads(out)
    (_loser_code, _loser_out, loser_err), = losers
    assert _refusal_body(loser_err).get("error", {}).get("code", "") == "ALREADY_CLAIMED", (
        f"the loser answered something else: {_report(answers)}"
    )
    details = _refusal_body(loser_err).get("error", {}).get("details", {})
    assert details.get("assignee") == winner["actor"], (
        f"the refusal named {details.get('assignee')!r}, not the holder's name "
        f"{winner['actor']!r}: {_report(answers)}"
    )
    assert details.get("expires_at") == winner["lease_expires_at"], (
        f"the refusal lost the lease's expiry, so the caller cannot wait for it: {_report(answers)}"
    )

    loser_name = next(name for name, _slot in RACERS if name != winner["actor"])
    after = asyncio.run(_board_after_race(board, "KBN-1", tuple(name for name, _slot in RACERS)))
    assert after["attempt_ids"] == [winner["attempt"]], (
        f"the board holds {after['attempt_ids']} for the card the race fought over: "
        f"{_report(answers)}"
    )
    assert len(after["audits"]) == 1, (
        f"the race audited {len(after['audits'])} leases: {_report(answers)}"
    )
    assert after["lease"] is not None, (
        f"the winner's lease is not live: {_report(answers)}"
    )
    assert after["lease"].actor_id == after["assignee"], (
        f"the live lease belongs to {after['lease'].actor_id}, the card names {after['assignee']} "
        f"as its assignee: {_report(answers)}"
    )
    assert after["held"] == {winner["actor"]: 1, loser_name: 0}, (
        f"the board's live leases after the race are {after['held']}: {_report(answers)}"
    )
    assert after["stage"] == "in_progress", (
        f"the winner left the card in {after['stage']}: {_report(answers)}"
    )
