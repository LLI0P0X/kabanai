"""The store's lock wait answers with a name, not with a traceback (docs/06 `BUSY`).

docs/09 names the two settings that make this a contract instead of a driver accident:
`database.busy_timeout_ms` is how long a caller waits for the store's write lock, and
`core.db` hands it to the driver **where the connection opens** — because the wait is
per connection, and SQLite's own default is a number nobody on this board chose.
docs/06 then names what happens when that wait runs out: `BUSY`, "nothing was read or
written, run the same call again", with the timeout in `details` so the caller knows
what it waited for. No service in the board raises it — it is the one refusal that
comes from the store — so nothing but a real second writer can prove it.

The other half of the promise is what this file spends its setup on: the refusal has to
be **true**. `BUSY` says the caller read nothing, so a caller that retries must get the
answer it would have got with no contention at all. A test that asserted a guard exists
could not show that; this one has a holder process commit real work, then asks the
refused call to run again once the lock has been handed over.

Why the holder is a subprocess: the write lock is a fact about processes and
connections, not about coroutines. `core.db` builds an engine per operation and SQLite
hands its write lock to whichever connection opened `BEGIN IMMEDIATE` first
(docs/09-enforcement), so a holder inside this process would be sharing the harness's
own machinery and the timing would prove nothing about a board where several agents hit
one file.

What is asserted, in order:

* **the configured wait is the wait the driver runs**: a read connection and a write
  transaction each report `PRAGMA busy_timeout` equal to `database.busy_timeout_ms`, at two
  moved values (*probed, not quoted*). The contended refusal below would pass with
  `connect_args={"timeout": …}` deleted, because the driver then waits its **own** default
  and the refusal still quotes the setting the test moved — so this is the half that proves
  the setting is what the store actually obeyed, on both of the paths `core.db` opens;
* the contended call exits `1` with `BUSY`, and its `details` are exactly the configured
  wait — quoted from the setting, which is what pins the "no magic numbers" rule here;
* the body carries **no** `legal` set and no card facts: the store refused before the
  board read anything, so a refusal that named legal moves would be invented;
* the refusal waited the configured time — not **shorter** (the store gave up before it had
  waited what its own refusal tells the caller it waited) and not longer than the
  configured wait plus the harness slack (a caller that retries would sit far longer than
  the number it was quoted); and the card is still where it was: the refused move wrote
  nothing;
* the **same** call after the holder commits succeeds, which is the whole promise of
  "run the same call again" — the refusal cost the caller a retry, not a different answer;
* and the one caller that **has** no caller — the lease housekeeping task — survives it:
  a sweep the store refuses costs that tick, the dead lease is still live when the lock is
  handed over, and the same task closes it on a later tick (docs/09-server-internals).

The time bounds below are harness bounds, not board rules: how long the parent will wait
for a fresh interpreter to reach the lock, how long the holder will keep the lock if nobody
lets go, how much later than the configured wait the parent may notice the refusal, and how
long the house is watched — one window long enough to contain a whole tick plus one refused
wait, then a few ticks after the lock moves. None of them is a number the board has an
opinion about; the pass path is far inside all of them, and the assertions say which one a
failure came near. The board's own numbers stay settings throughout
(`database.busy_timeout_ms`, `housekeeping.tick_s`, `lease.agent_ttl_min`).
"""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import kabanai.core.dtime as dtime
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import busy_timeout_ms, readonly, transaction
from kabanai.main import housekeeping
from kabanai.modules.attempts.service import history

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The wait this board is driven with, set through the env overlay
#: (`KABANAI_DATABASE__BUSY_TIMEOUT_MS`) rather than passed to anything: the point is
#: that the services read *their* setting, so the test moves the setting and both sides
#: of the assertion follow it. Short on purpose, so the refusal arrives quickly — and
#: deliberately not the shipped default, because only a moved setting proves the wait is
#: configured rather than left at the driver's.
BUSY_WAIT_MS = 250

#: A second value for the pin below, chosen far from the first so no coincidence can bridge
#: them: one value could be reported by a literal typed into the wrong place or by a default
#: that happens to match, while a pair can only come from the setting being read again.
BUSY_WAIT_ALT_MS = 1500

#: How much later than the configured wait this process is allowed to **notice** the
#: refusal. The driver's own deadline is exact; what is not exact is everything between the
#: moment the driver gave up and the moment the parent reads its own clock — the engine's
#: teardown, the event-loop handoff, the error body on its way out of the CLI. Measured on
#: this board a 250 ms wait came back at ~0.254 s, so the slack is what separates a bound
#: that proves the wait is the configured one from a bound that only proves the caller is
#: not wedged. It is a harness bound, like the two above, not a board rule.
WAIT_SLACK_S = 1.0

#: How long the parent waits for the holder process to start and take the lock. A fresh
#: interpreter importing the server stack; measured on this board the holder gets there
#: in a fraction of it, and the bound only decides how long a broken harness hangs.
HOLDER_START_S = 20.0

#: The holder's own ceiling on the hold. It has to outlast the parent's whole sequence —
#: the startup allowance above, then the refused call's wait, then the release — because
#: a hold that ended here instead of on the release marker would make the retry below
#: prove nothing. Being generous costs nothing (the holder let go the moment the marker
#: appears, which is asserted), so the slack is the refused wait again rather than a
#: number picked to look safe.
HOLDER_HOLD_S = f"{HOLDER_START_S + 2 * BUSY_WAIT_MS / 1000:.3f}"

#: `housekeeping.tick_s`, as a setting, for the walk that needs the house **alive**: the
#: non-positive value is docs/09's sweep-once-and-stop hook, which would make "it survived"
#: unobservable, so this one asks for a real tick. One second is short enough that the
#: whole walk fits in a few seconds and long enough that a refused wait fits inside a tick.
TICK_S = 1

#: `lease.agent_ttl_min`, taken exactly as tests/test_lease_expiry.py takes it: the shortest
#: window the claim's own entry gate still calls live. The board's one time source
#: (`core.dtime.now`) is then moved past it, so the lease is dead without the test sleeping
#: through a minute.
LEASE_TTL_MIN = 1

#: How long the write lock is held **after** the house starts: enough for a whole tick plus
#: one refused wait, with the harness slack on top, so the sweep the house attempted during
#: this window can only have been the refused one.
HOLD_WINDOW_S = 2.5

#: The holder's ceiling for that walk: the startup allowance **plus** the window above, and
#: the release marker still decides when the hold actually ends.
HOUSE_HOLD_S = f"{HOLDER_START_S + HOLD_WINDOW_S + WAIT_SLACK_S:.3f}"

#: How long the house is given, once the lock has moved, to close the lease it was refused.
#: Several ticks rather than one, because a sweep that contends burns its wait before it
#: can succeed.
AFTER_RELEASE_S = 6.0

#: How often the wait-for-closure loop asks the board — a poll interval like the holder's
#: own, not a number the board has an opinion about.
POLL_S = 0.1

#: What an unswept dead lease and a swept one look like in `attempts.status`. The first half
#: is load-bearing rather than obvious: docs/03-notes keeps a dead lease at `leased` until
#: housekeeping flips it, which is why "still `leased` during the hold" is the evidence that
#: the sweep was refused and not merely late.
LEASED = "leased"
EXPIRED = "expired"

#: The driver one writer runs, as its own process — the shape `tests/test_claim_race.py`
#: uses, so a failure shows a real traceback at real line numbers.
#:
#: argv: <lock-held-marker> <release-marker> <hold-seconds>
CHILD = '''\
# One writer that keeps the store's write lock until the parent says let go.
#
# `core.db.transaction()` opens `BEGIN IMMEDIATE`, so the write lock belongs to this
# transaction from the moment it opens. The `UPDATE` that follows writes a column's own
# value back to itself: it changes nothing anyone cares about, and it exists to make
# this a real writer, so the contention below is about a write and not about a
# transaction that opened a lock it never used.

import asyncio
import sys
import time
from pathlib import Path

from kabanai.core.db import transaction

HELD = Path(sys.argv[1])
RELEASE = Path(sys.argv[2])
HOLD = float(sys.argv[3])


async def hold() -> str:
    async with transaction() as conn:
        await conn.exec_driver_sql("UPDATE cards SET title_en = title_en")
        HELD.write_text("locked")
        deadline = time.monotonic() + HOLD
        while not RELEASE.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
    return "released" if RELEASE.exists() else "deadline"


print(asyncio.run(hold()))
'''


def _report(code: int, out: str, err: str) -> str:
    """The holder's whole answer, for the assertions that need it when it goes wrong."""

    return f"exit {code}\nout {out!r}\nerr {err!r}"


async def test_the_configured_wait_is_the_wait_the_connection_runs(board, monkeypatch) -> None:
    """`database.busy_timeout_ms` reaches the driver, on both paths `core.db` opens.

    docs/09 puts the wait **where connections open** and names it per connection, because
    the driver has its own default and that default is a number nobody on this board chose.
    Without this pin the contended walk below would still pass with the connect argument
    dropped: the store would wait the driver's default, the refusal would still quote the
    moved setting back at the caller, and the `details` body would be a number the board
    never configured. So the driver is asked what it will wait — through the read
    connection and through the write transaction, the two places `BUSY` can be raised — at
    two values, so a literal left in either path shows up as a mismatch.

    Nothing is written here: the transaction this opens commits an empty change, and what
    matters is the state the connection reports about itself.
    """

    for ms in (BUSY_WAIT_MS, BUSY_WAIT_ALT_MS):
        monkeypatch.setenv("KABANAI_DATABASE__BUSY_TIMEOUT_MS", str(ms))
        assert busy_timeout_ms() == ms, (
            "the setting under test is not the one the services read, so the assertions"
            " below would compare the driver against a number nobody set"
        )
        async with readonly() as conn:
            reading = (await conn.exec_driver_sql("PRAGMA busy_timeout")).fetchone()
        assert reading is not None and reading[0] == ms, (
            f"the read connection will wait {reading[0] if reading else '?'}ms, not the"
            f" configured {ms}ms: the wait never reached the driver"
        )
        async with transaction() as conn:
            writing = (await conn.exec_driver_sql("PRAGMA busy_timeout")).fetchone()
        assert writing is not None and writing[0] == ms, (
            f"the write transaction will wait {writing[0] if writing else '?'}ms, not the"
            f" configured {ms}ms: a `BUSY` raised there would quote a wait this board"
            " never set"
        )


def test_a_write_that_keeps_the_lock_is_refused_as_busy(board, call, monkeypatch) -> None:
    """docs/06 `BUSY`: the store refused, so the body names the store and nothing else."""

    monkeypatch.setenv("KABANAI_DATABASE__BUSY_TIMEOUT_MS", str(BUSY_WAIT_MS))
    assert busy_timeout_ms() == BUSY_WAIT_MS, (
        "the setting under test is not the one the services read, so the refusal's"
        " `details` would quote a number this test never set"
    )

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", "one writer holds"],
    ):
        code, _result, err = call(argv)
        assert code == 0, f"the board refused the setup walk: {err}"

    markers = Path(board).parent / "busy-markers"
    markers.mkdir()
    driver = Path(board).parent / "lock-holder.py"
    driver.write_text(CHILD)
    held, release = markers / "lock-held", markers / "let-go"

    holder = subprocess.Popen(
        [sys.executable, str(driver), str(held), str(release), HOLDER_HOLD_S],
        env={**os.environ, "KABANAI_DB": board, "PYTHONPATH": f"{REPO_ROOT}/backend"},
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + HOLDER_START_S
    while not held.exists() and time.monotonic() < deadline and holder.poll() is None:
        time.sleep(0.01)
    if not held.exists():
        out, err = holder.communicate(timeout=5)
        raise AssertionError(
            f"the holder never reached the write lock within {HOLDER_START_S}s:"
            f" {_report(holder.returncode, out, err)}"
        )

    move = ["card", "move", "KBN-1", "--to", "refinement", "--actor", "llipox", "--reason", "walk"]
    started = time.monotonic()
    code, _result, err = call(move)
    waited = time.monotonic() - started
    try:
        assert code == 1, (
            f"a contended write was accepted, or answered with a traceback: {err}"
        )
        error = json.loads(err)["error"]
        assert error["code"] == "BUSY", (
            f"the store answered something the caller cannot act on: {error}"
        )
        assert error["details"] == {"busy_timeout_ms": BUSY_WAIT_MS}, (
            "the refusal did not quote the configured wait back to the caller"
        )
        assert "legal" not in error, (
            "the store refused before any card was read, so a `legal` set in this body"
            " would be a fact the board never looked at"
        )
        assert waited >= BUSY_WAIT_MS / 1000, (
            f"the caller gave up after {waited:.3f}s, below the {BUSY_WAIT_MS}ms it was"
            " configured to wait: that refusal is a driver default, not a wait"
        )
        assert waited <= BUSY_WAIT_MS / 1000 + WAIT_SLACK_S, (
            f"the caller sat {waited:.3f}s, further past the {BUSY_WAIT_MS}ms it was"
            f" configured to wait than the {WAIT_SLACK_S}s of harness slack: the refusal"
            " quotes a wait the caller did not actually get"
        )
        assert call(["card", "show", "KBN-1"])[1]["stage"] == "backlog", (
            "the move the store refused still wrote the card"
        )
    finally:
        # The hold ends here whatever the assertions above decided, so a failing
        # assertion cannot leave a writer holding the board's lock for the rest of the
        # suite; and which of its two exits the holder took is asserted outside the
        # `finally`, where it cannot bury the failure that started this cleanup.
        release.write_text("go")
        out, err = holder.communicate(timeout=10)
    assert holder.returncode == 0, (
        f"the holder died while holding the lock: {_report(holder.returncode, out, err)}"
    )
    assert out.strip() == "released", (
        "the holder let go on its own ceiling instead of on the release marker, so the"
        f" retry below proves nothing about the lock being handed over: {out!r}"
    )

    code, _result, err = call(move)
    assert code == 0, f"the refused call was not the same call again once the lock moved: {err}"
    assert call(["card", "show", "KBN-1"])[1]["stage"] == "refinement", (
        "the retry answered success and the card did not move"
    )


async def _attempt_status(card_ref: str, attempt: str) -> str:
    """One attempt row's `status`, read the way the board's own read surface reads it."""

    async with readonly() as conn:
        rows = [row for row in await history(conn, card_ref=card_ref) if row.id == attempt]
    assert len(rows) == 1, (
        f"this test filed one claim and the board answers {len(rows)} rows for it"
    )
    return rows[0].status


def _crash(task: asyncio.Task) -> str | None:
    """What the house task died of, if it died raising; `None` while it keeps running.

    Reading `.exception()` is also what stops asyncio printing "Task exception was never
    retrieved" at exit: a house that ended on the refusal this test is about should fail on
    the assertion below, with the refusal in its message, and not on a loose warning.
    """

    if not task.done() or task.cancelled():
        return None
    error = task.exception()
    return None if error is None else f"{type(error).__name__}: {error}"


async def _house_across_the_handoff(release: Path, card_ref: str, attempt: str) -> dict:
    """Watch one house task sweep through the hold, then after the lock moves.

    The task starts **after** the writer already owns the write lock, so its very first
    tick walks into the contention; the release marker is written from inside this
    function, between the two reads, which is the only way the walk can say "the same house
    closed it later" instead of "some other run closed it".
    """

    task = asyncio.create_task(housekeeping())
    seen: dict[str, object] = {}
    try:
        await asyncio.sleep(HOLD_WINDOW_S)
        seen["during"] = await _attempt_status(card_ref, attempt)
        seen["alive_during"] = not task.done()
        seen["crash"] = _crash(task)
        release.write_text("go")
        deadline = time.monotonic() + AFTER_RELEASE_S
        while time.monotonic() < deadline:
            if await _attempt_status(card_ref, attempt) != LEASED or task.done():
                break
            await asyncio.sleep(POLL_S)
        seen["after"] = await _attempt_status(card_ref, attempt)
        seen["alive_after"] = not task.done()
        seen["crash"] = _crash(task)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    return seen


def test_the_house_survives_a_sweep_the_store_refuses(board, call, monkeypatch) -> None:
    """docs/09-server-internals: a refused sweep costs a tick, not the lease house.

    `BUSY` tells its caller to run the same call again, and a background task has no caller
    to do that; docs/09 says the retry is the next tick. Nothing else in this file can prove
    it — every other walk here *is* a caller, and each ends the moment it is refused. What is
    at stake is the board's only backstop while the runner wrapper does not exist: a house
    that died on its first contention leaves every dead lease live, every stranded card
    unclaimable (`ALREADY_CLAIMED`) and no timeout routing at all, quietly, for the life of
    the process.

    So the walk is the board's own rather than a guard inspected: a card an agent holds, a
    lease dead by the board's clock but unswept, and a second writer owning the write lock
    across a whole tick — then the lock handed over, and this same task expected to close the
    lease on a later tick. Still `leased` during the hold is what makes the contention real
    rather than decorative (docs/03-notes: an unswept dead lease keeps `status='leased'`, so
    this is the sweep being refused, not merely late); closed afterwards by the same task is
    what proves it survived; and the holder letting go on the release marker rather than on
    its own ceiling is what proves the lock was held for the whole window.
    """

    for name, value in (
        ("KABANAI_DATABASE__BUSY_TIMEOUT_MS", str(BUSY_WAIT_MS)),
        ("KABANAI_HOUSEKEEPING__TICK_S", str(TICK_S)),
        ("KABANAI_LEASE__AGENT_TTL_MIN", str(LEASE_TTL_MIN)),
    ):
        monkeypatch.setenv(name, value)
    assert resolve_system_settings().housekeeping.tick_s == TICK_S, (
        "the house would run on a tick this test never set, so the window below would"
        " contain no sweep at all"
    )

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "held by a lease nobody swept",
        ],
        ["card", "move", "KBN-1", "--to", "refinement", "--actor", "llipox", "--reason", "shaped"],
        ["card", "move", "KBN-1", "--to", "ready", "--actor", "llipox", "--reason", "ready"],
        ["agent", "add", "worker", "--project", "kaban", "--level", "1"],
    ):
        code, _result, err = call(argv)
        assert code == 0, f"the board refused the setup walk: {err}"
    code, body, err = call(["attempt", "claim", "KBN-1", "--actor", "worker"])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(body["attempt"])

    # The lease is dead by the board's own clock and unswept, which is the state docs/03
    # says only housekeeping can end — the reason this task is worth keeping alive.
    real = dtime.now
    monkeypatch.setattr(
        dtime,
        "now",
        lambda: real() + timedelta(minutes=LEASE_TTL_MIN + 1),
    )
    assert asyncio.run(_attempt_status("KBN-1", attempt)) == LEASED, (
        "the claim did not leave a live-looking lease for the house to bury"
    )

    markers = Path(board).parent / "house-markers"
    markers.mkdir()
    driver = Path(board).parent / "lock-holder.py"
    driver.write_text(CHILD)
    held, release = markers / "lock-held", markers / "let-go"

    holder = subprocess.Popen(
        [sys.executable, str(driver), str(held), str(release), HOUSE_HOLD_S],
        env={**os.environ, "KABANAI_DB": board, "PYTHONPATH": f"{REPO_ROOT}/backend"},
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    start = time.monotonic()
    while not held.exists() and time.monotonic() < start + HOLDER_START_S and holder.poll() is None:
        time.sleep(0.01)
    if not held.exists():
        out, err = holder.communicate(timeout=5)
        raise AssertionError(
            f"the holder never reached the write lock within {HOLDER_START_S}s:"
            f" {_report(holder.returncode, out, err)}"
        )

    try:
        seen = asyncio.run(_house_across_the_handoff(release, "KBN-1", attempt))
    finally:
        release.write_text("go")
        out, err = holder.communicate(timeout=10)

    assert holder.returncode == 0 and out.strip() == "released", (
        "the second writer let go on its own ceiling instead of on this test's marker, so"
        f" the lock was not held across the window it was watched for: "
        f"{_report(holder.returncode, out, err)}"
    )
    assert seen["crash"] is None, (
        f"the housekeeping task ended on a refusal: {seen['crash']}"
    )
    assert seen["during"] == LEASED, (
        "the sweep closed the lease while a second writer owned the write lock, so this"
        " board never asked the house the question under test: no sweep was refused"
    )
    assert seen["alive_during"] and seen["alive_after"], (
        f"the house stopped keeping its tick (alive during the hold: {seen['alive_during']},"
        f" after the lock moved: {seen['alive_after']})"
    )
    assert seen["after"] == EXPIRED, (
        f"the lease was still {seen['after']!r} {AFTER_RELEASE_S}s after the lock was handed"
        " over: one refused tick ended the house, and no later tick came"
    )
    assert call(["card", "show", "KBN-1"])[1]["stage"] == "ready", (
        "the sweep that eventually ran closed the lease and left the card stranded off ready"
    )
