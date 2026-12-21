"""KBN-80: the runner loop composes the duties (docs/09 Worker runner).

The shape the sibling wrapper tests walk — a real temporary git repository (a
local bare origin: real git, no network, no credential) and the wrapper's real
duties (KBN-76 through KBN-79, composed by `kabanai_worker.loop.run_loop`) —
with the two stand-ins this card's proof shape names (KBN-80 picture 8): a
fake board (a `BoardClient` double that answers the body shapes the board's own
door carries and records every call on one timeline) and a stand-in driver (a
`SessionDriver` double). The production MCP client stays owed (picture 3), so
the loop is driven against the injected double; picture 4's reading keeps no
test sleeping for real (the injected sleeper records the durations instead).

The four acceptance items, each proven here:

* the loop composes docs/09's order — the call order the cycle keeps is the
  forced real order (picture 1's reading: docs/09's pipeline is nominal,
  docs/05's duty list is not temporal, and the worktree dependency forces
  next_task -> prepare -> sync -> spawn -> push + report -> close);
* NO_TASK backs off the configured `idle_backoff_s` and polls again — the
  backoff is read from config, never a literal (two walks, two values);
* the lease is renewed during the session — `renew_lease` is paced by the loop
  at `heartbeat_interval_s`, the loop being heartbeat.py's first reader
  (two walks, two intervals);
* the protocol's `next_task` surfaces board refusals by name — over the real
  door: `MALFORMED_COLUMN` arrives as a `BoardRefusal` naming the damaged
  row, `NO_TASK` is the ordinary answer and never a refusal.

Plus the one refusal the host settings own: a config that names no project is
refused loudly — a pick that named none would guess which queue to read
(docs/06 `next_task`'s M1 amendment, CLAUDE.md's never-defaulting-a-missing-
project).
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from kabanai_worker.board import NO_TASK, BoardRefusal, unwrap_pick
from kabanai_worker.config import BoardSettings, DriverSettings, GitSettings, WorkerSettings
from kabanai_worker.driver import DriverError, DriverResult, PermissionProfile, SpawnRequest
from kabanai_worker.git import GitError
from kabanai_worker.heartbeat import heartbeat_interval_s
from kabanai_worker.loop import LoopError, SettingsReader, Sleeper, run_loop
from test_wrapper_git import PROJECT, DoorBoard, _git, _make_origin, _reject_pushes

KEY = "KBN-80"
#: A synthetic attempt id; its first six characters name the worktree directory
#: (the git duty's rule, docs/07 execution layout).
ATTEMPT_ID = "01KBN80WRAPPER000000000001"
TITLE = "upload retry mechanism"
BRANCH = f"kaban/{KEY}-upload-retry-mechanism"
#: The board door the host declares for the session's MCP config (KBN-78
#: open point 8's reading: a host-side mirror).
DOOR = "http://board.test/mcp"
TOKEN = "test-token"
#: The rendered 04 payload duty 3 pins as the initial prompt — the card id in
#: its first line (docs/05 duty 3).
PAYLOAD = f"CARD {KEY} [in_progress] domain=code priority=P2 min_level=2\nTITLE: {TITLE}\n"

#: The `next_task` success body's shape, measured on the tree (docs/06's row:
#: atomic claim + lease; the attempt id feeds prepare, the heartbeat, the close).
PICK_BODY: dict[str, Any] = {
    "key": KEY,
    "attempt": ATTEMPT_ID,
    "stage": "in_progress",
    "lease_expires_at": "2026-12-17T13:00:00+00:00",
}
#: The refusal body the door renders for the ordinary empty queue (docs/06:
#: "Returns `NO_TASK` otherwise") — measured on the tree.
NO_TASK_BODY: dict[str, Any] = {
    "error": {
        "code": NO_TASK,
        "message": f"no card in project {PROJECT} is available to this actor",
        "details": {"project": PROJECT, "level": 2},
    }
}
#: The refusal body the door renders for a renewal of a dead lease (docs/06
#: `heartbeat`: "A dead lease is `STALE_LEASE`, not a renewal") — the
#: expired-lease leg's shape, measured on the tree: the message names the
#: attempt and the stamp the lease died at, and `details` carries the stamp.
STALE_LEASE_BODY: dict[str, Any] = {
    "error": {
        "code": "STALE_LEASE",
        "message": f"the lease on attempt {ATTEMPT_ID} died at 2026-12-17T12:00:00+00:00",
        "details": {"lease_expires_at": "2026-12-17T12:00:00+00:00"},
    }
}

#: The drive's deadlock guard — a test-harness deadline, not an operational
#: constant: the loop is driven until the debrief lands, and a loop that never
#: lands it fails the test rather than hanging the suite.
_DEADLINE_S = 30


# --------------------------------------------------------------------------
# The stand-ins the acceptance names: a fake board and a stand-in driver
# --------------------------------------------------------------------------


class FakeBoard:
    """The `BoardClient` double: canned bodies, every call on one timeline.

    Each verb answers the body shape the board's own door carries (the shapes
    measured on the tree), and `next_task` converts through the shipped
    `unwrap_pick` — the protocol's shape (picture 2's reading: NO_TASK is the
    ordinary answer, every other refusal a `BoardRefusal`). Every call, the
    driver's included (the timeline is shared), is recorded on one list the
    order test asserts; `closed` fires when the debrief lands — the test's cue
    to stop the loop the production way (cancellation, picture 8).
    """

    def __init__(
        self,
        timeline: list[Any],
        bodies: list[dict[str, Any]],
        heartbeat_body: dict[str, Any] | None = None,
        heartbeat_hook: Callable[[], None] | None = None,
    ) -> None:
        self._timeline = timeline
        self._bodies = list(bodies)
        #: When set, every renewal answers this body instead of the success
        #: one (the refused-renewal leg's board shape).
        self._heartbeat_body = heartbeat_body
        #: Called on every renewal before the body answers — the hook that
        #: lets a blocked session know the renewal has been attempted.
        self._heartbeat_hook = heartbeat_hook
        self.closed = asyncio.Event()

    async def next_task(
        self, project: str, domains: list[str] | None = None
    ) -> dict[str, Any] | None:
        self._timeline.append(("next_task", project))
        body = self._bodies.pop(0) if self._bodies else NO_TASK_BODY
        return unwrap_pick(body)

    async def get_card(self, card_key: str) -> dict[str, Any]:
        self._timeline.append(("get_card", card_key))
        return {"key": card_key, "payload": PAYLOAD}

    async def get_card_raw(self, card_key: str) -> dict[str, Any]:
        self._timeline.append(("get_card_raw", card_key))
        return {
            "key": card_key,
            "title_en": TITLE,
            "branch": None,
            "links": [],
            "stage": "in_progress",
        }

    async def get_skills(self, project: str) -> dict[str, Any]:
        self._timeline.append(("get_skills", project))
        return {"skills": []}

    async def link_branch(self, card_key: str, branch: str, base: str) -> dict[str, Any]:
        self._timeline.append(("link_branch", card_key, branch, base))
        # The door's own shape, measured on the tree.
        return {"branch": branch, "base": base, "status": "open"}

    async def report_branch_state(
        self, card_key: str, branch: str, state: str, head_sha: str | None = None
    ) -> dict[str, Any]:
        self._timeline.append(("report_branch_state", card_key, branch, state, head_sha))
        return {"branch": branch, "status": state, "head_sha": head_sha}

    async def get_attempts(self, card_key: str, limit: int | None = None) -> dict[str, Any]:
        self._timeline.append(("get_attempts", card_key))
        return {"attempts": [{"attempt": ATTEMPT_ID, "status": "leased"}]}

    async def post_debrief(
        self,
        attempt_id: str,
        failure_class: str,
        summary: str,
        pointers: dict[str, Any],
        suggestion: str | None = None,
    ) -> dict[str, Any]:
        self._timeline.append(("post_debrief", attempt_id, failure_class))
        self.closed.set()
        return {
            "attempt": attempt_id,
            "status": "failed",
            "outcome": "failure",
            "failure_class": failure_class,
        }

    async def heartbeat(
        self, attempt_id: str | None = None, project: str | None = None
    ) -> dict[str, Any]:
        self._timeline.append(("heartbeat", attempt_id))
        if self._heartbeat_hook is not None:
            self._heartbeat_hook()
        if self._heartbeat_body is not None:
            return dict(self._heartbeat_body)
        return {
            "attempt": attempt_id,
            "heartbeat_at": "2026-12-17T12:50:00+00:00",
            "lease_expires_at": "2026-12-17T13:35:00+00:00",
        }


class StandInDriver:
    """The stand-in driver the acceptance names: records the spawn, answers.

    The session answers at once with the result envelope docs/05's outputs
    name; the spawn request it was handed is kept for the composition's
    assertions (the prompt, the workdir, the door, the permission profile).
    """

    def __init__(self, timeline: list[Any]) -> None:
        self._timeline = timeline
        self.requests: list[SpawnRequest] = []

    def spawn(self, request: SpawnRequest) -> DriverResult:
        self._timeline.append(("spawn", request.workdir))
        self.requests.append(request)
        return DriverResult(
            exit_code=0,
            usage={"input_tokens": 10, "output_tokens": 2},
            transcript='{"type":"result","subtype":"success"}\n',
        )


class PacedDriver:
    """The stand-in whose session runs long enough to be paced: `spawn` blocks
    on `release` until the controlling sleeper lets the session end (picture
    4's proof shape — the loop's touches during the session are countable).
    """

    def __init__(self, timeline: list[Any], release: threading.Event) -> None:
        self._timeline = timeline
        self._release = release

    def spawn(self, request: SpawnRequest) -> DriverResult:
        self._timeline.append(("spawn", request.workdir))
        self._release.wait()
        return DriverResult(exit_code=0, transcript='{"type":"result"}\n')


class RefusingDriver:
    """The stand-in whose spawn fails: the driver could not answer the
    contract, so the session never answers — the boundary corner (KBN-80
    round 2's reading): no result exists to file, and no close runs.
    """

    def __init__(self, timeline: list[Any]) -> None:
        self._timeline = timeline

    def spawn(self, request: SpawnRequest) -> DriverResult:
        self._timeline.append(("spawn", request.workdir))
        raise DriverError("the CLI did not answer the result JSON")


@dataclass
class World:
    """One test's world: the host settings, the fake board, the stand-in
    driver, the recording sleeper, the settings reader, and the shared
    timeline."""

    settings: WorkerSettings
    board: FakeBoard
    driver: Any
    sleeper: Sleeper
    timeline: list[Any]
    sleeps: list[float]
    origin: Path
    clone: Path
    worktree: Path
    runs_dir: Path
    stage_model_reader: SettingsReader


def _recording_sleeper(timeline: list[Any], sleeps: list[float]) -> Sleeper:
    """The sleeper that records: every duration lands on the timeline and the
    list, and each call yields to the event loop — a sleeper that answered at
    once would otherwise let the pacing task spin the loop without giving the
    session's completion a turn.
    """

    async def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        timeline.append(("sleep", seconds))
        await asyncio.sleep(0)

    return sleeper


def _controlling_sleeper(
    timeline: list[Any], sleeps: list[float], release: threading.Event, release_at: int
) -> Sleeper:
    """The sleeper that paces the proof (picture 4's proof shape): the calls
    before `release_at` answer at once — each one a touch the loop paced — and
    the call that releases the session holds the pacing task here until the
    cycle's `finally` cancels it, so the touches are exactly countable.
    """

    async def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        timeline.append(("sleep", seconds))
        if len(sleeps) >= release_at:
            # The session's last tick: let the spawn answer and hold the
            # pacing task here until the cycle cancels it.
            release.set()
            await asyncio.Event().wait()

    return sleeper


def _model_reader(model: str | None) -> SettingsReader:
    """The settings-chain reader double (KBN-89): answers the settings body
    with `models.in_progress` set to `model` — `None` is the chain naming no
    override (the StageModels default), so the spawn carries no model. The
    body is non-empty so the cycle's `unwrap` reads it as a success."""

    async def read(project: str) -> dict[str, Any]:
        return {"models": {"refinement": None, "in_progress": model, "in_review": None}}

    return read


def _no_override_reader() -> SettingsReader:
    """The default world's reader: the chain names no override (every stage
    null), so the spawn carries no model — the CLI's default answers."""

    return _model_reader(None)


def _world(
    root: Path,
    *,
    bodies: list[dict[str, Any]],
    timeline: list[Any] | None = None,
    sleeps: list[float] | None = None,
    driver: Any | None = None,
    sleeper: Sleeper | None = None,
    heartbeat_body: dict[str, Any] | None = None,
    heartbeat_hook: Callable[[], None] | None = None,
    project: str = PROJECT,
    heartbeat_min: int = 10,
    idle_backoff_s: int = 300,
    stage_model_reader: SettingsReader | None = None,
) -> World:
    """One world on a real origin: the host settings the duties read, the fake
    board over `bodies`, the stand-in driver and the recording sleeper. The
    timeline and the sleeps list may be supplied by the caller — the paced
    test's driver and controlling sleeper share them with the board. The
    settings reader (KBN-89) defaults to one the chain names no override for;
    a test that exercises the override injects its own.
    """

    origin = _make_origin(root)
    cache_dir = root / "cache"
    runs_dir = root / "runs"
    settings = WorkerSettings(
        git=GitSettings(repo_cache_dir=str(cache_dir), git_hosts={PROJECT: str(origin)}),
        board=BoardSettings(mcp_url=DOOR, token=TOKEN),
        # A permission profile the defaults do not carry: the composition must
        # read it from the config, never from a literal (picture 5).
        driver=DriverSettings(
            allowed_tools=["Read", "mcp__kabanai__*"], permission_mode="acceptEdits"
        ),
        project=project,
        heartbeat_min=heartbeat_min,
        idle_backoff_s=idle_backoff_s,
        runs_dir=str(runs_dir),
    )
    shared_timeline: list[Any] = [] if timeline is None else timeline
    shared_sleeps: list[float] = [] if sleeps is None else sleeps
    board = FakeBoard(shared_timeline, bodies, heartbeat_body, heartbeat_hook)
    standin = driver if driver is not None else StandInDriver(shared_timeline)
    paced = sleeper if sleeper is not None else _recording_sleeper(shared_timeline, shared_sleeps)
    reader = stage_model_reader if stage_model_reader is not None else _no_override_reader()
    return World(
        settings=settings,
        board=board,
        driver=standin,
        sleeper=paced,
        timeline=shared_timeline,
        sleeps=shared_sleeps,
        origin=origin,
        clone=cache_dir / f"{PROJECT}.git",
        worktree=cache_dir / "worktrees" / f"{KEY}-{ATTEMPT_ID[:6]}",
        runs_dir=runs_dir,
        stage_model_reader=reader,
    )


def _run(world: World) -> None:
    """Drive the loop until the debrief lands, then stop it the production
    way: cancellation (picture 8's reading — the loop catches nothing, and a
    cancelled daemon task ends with `CancelledError`). A loop that dies
    before the debrief fails the drive with its own failure, not the
    deadline: the wait settles on whichever of the two completes first.
    """

    async def drive() -> None:
        task = asyncio.create_task(
            run_loop(
                world.board,
                world.settings,
                driver=world.driver,
                sleeper=world.sleeper,
                stage_model_reader=world.stage_model_reader,
            )
        )
        closed = asyncio.ensure_future(world.board.closed.wait())
        try:
            done, _pending = await asyncio.wait(
                {task, closed}, timeout=_DEADLINE_S, return_when=asyncio.FIRST_COMPLETED
            )
            if task in done:
                # The loop ended before the debrief: surface its failure.
                await task
            elif closed in done:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            else:
                raise TimeoutError(
                    f"the loop did not land the debrief within {_DEADLINE_S}s"
                )
        finally:
            closed.cancel()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    asyncio.run(drive())


# --------------------------------------------------------------------------
# Acceptance 1: the loop composes docs/09's order
# --------------------------------------------------------------------------


def test_the_loop_composes_the_forced_order(tmp_path: Path) -> None:
    """The cycle keeps docs/09's order as the forced real order (picture 1's
    reading): `next_task` -> prepare -> skills sync -> prompt -> spawn -> push
    + report -> close -> cleanup. The worktree dependency forces it — the sync
    writes into the worktree prepare makes, and prepare exists only after the
    pick names the card — so docs/09's nominal pipeline (sync first) is not
    what the test asserts; the duty list docs/05 states is not temporal.
    """

    world = _world(tmp_path, bodies=[PICK_BODY])
    _run(world)

    verbs = [entry[0] for entry in world.timeline]
    # The head of the order: the pick, the git duty's prepare (the card read,
    # the branch registered), the skills sync, the prompt, the spawn.
    assert verbs[:6] == [
        "next_task",
        "get_card_raw",
        "link_branch",
        "get_skills",
        "get_card",
        "spawn",
    ], verbs
    # The tail: push + report, then the close — with nothing but the paced
    # lease touches between the spawn and the report.
    spawn_at = verbs.index("spawn")
    report_at = verbs.index("report_branch_state")
    assert report_at > spawn_at, verbs
    between = verbs[spawn_at + 1 : report_at]
    assert set(between) <= {"heartbeat", "sleep"}, between
    assert verbs.index("get_attempts") > report_at, verbs
    assert verbs.index("post_debrief") > verbs.index("get_attempts"), verbs
    # The report carries the state and the head the push actually produced
    # (KBN-76's rule), and the origin carries that head on the branch.
    report = world.timeline[report_at]
    assert report[3] == "pushed", report
    remote = _git(["ls-remote", "origin", BRANCH], cwd=world.clone)
    assert report[4] in remote, f"the origin does not carry the reported head: {remote}"
    # The cleanup ran after the close: a clean worktree is removed (docs/07).
    assert not world.worktree.exists(), "the worktree was left behind"
    # The spawn carried duty 3's inputs: the rendered payload as the prompt,
    # the worktree prepare made, the host-declared door and bearer, and the
    # permission profile read from the config (picture 5).
    request = world.driver.requests[0]
    assert request.prompt == PAYLOAD, request.prompt
    assert request.workdir == world.worktree, request.workdir
    assert request.mcp_url == DOOR and request.token == TOKEN, request
    assert request.permission_profile == PermissionProfile(
        allowed_tools=tuple(world.settings.driver.allowed_tools),
        permission_mode=world.settings.driver.permission_mode,
    ), request.permission_profile
    # The close filed the wrapper's own debrief (class `other`: the session
    # exited clean, never timed out) and duty 5 saved the transcript.
    assert world.timeline[verbs.index("post_debrief")] == (
        "post_debrief",
        ATTEMPT_ID,
        "other",
    ), world.timeline
    transcript = world.runs_dir / date.today().isoformat() / f"{KEY}-{ATTEMPT_ID}.jsonl"
    assert transcript.is_file(), "the transcript was not saved where docs/05 names"


# --------------------------------------------------------------------------
# Acceptance 2: NO_TASK backs off the configured idle_backoff_s
# --------------------------------------------------------------------------


def test_no_task_backs_off_the_configured_idle_backoff_and_polls_again(
    tmp_path: Path,
) -> None:
    """`NO_TASK` is the ordinary empty queue (picture 2's reading): the cycle
    backs off `worker.idle_backoff_s` — read from the host config, never a
    literal — and polls again. Two walks carry two configured values, so a
    literal could not answer both.
    """

    for backoff in (17, 23):
        root = tmp_path / f"backoff-{backoff}"
        world = _world(root, bodies=[NO_TASK_BODY, PICK_BODY], idle_backoff_s=backoff)
        _run(world)

        verbs = [entry[0] for entry in world.timeline]
        # The backoff sits between the two polls: NO_TASK, back off, poll
        # again — and the cycle then runs on the second poll's pick.
        assert verbs[:3] == ["next_task", "sleep", "next_task"], verbs
        assert world.timeline[1] == ("sleep", backoff), world.timeline[1]
        assert world.sleeps[0] == backoff == world.settings.idle_backoff_s, world.sleeps
        # The default is 300: neither walk slept it, and the configured value
        # is what the loop read.
        assert backoff != 300, "the walk must not coincide with the default"


# --------------------------------------------------------------------------
# Acceptance 3: the lease is renewed during the session, paced by the loop
# --------------------------------------------------------------------------


def test_the_lease_is_renewed_during_the_session_paced_by_the_loop(
    tmp_path: Path,
) -> None:
    """The spawn blocks (a subprocess off the event loop, picture 4's reading);
    the loop paces `renew_lease` beside it at `heartbeat_interval_s` — the
    loop being heartbeat.py's first reader (KBN-77). Two walks carry two
    intervals, so the pacing is the config's and not a literal; the
    controlling sleeper releases the session on its fourth call, after three
    touches have landed, and holds the pacing task until the session's
    `finally` cancels it — the touches are exactly countable.
    """

    for heartbeat_min, interval in ((7, 420), (3, 180)):
        root = tmp_path / f"heartbeat-{heartbeat_min}"
        release = threading.Event()
        timeline: list[Any] = []
        sleeps: list[float] = []

        world = _world(
            root,
            bodies=[PICK_BODY],
            timeline=timeline,
            sleeps=sleeps,
            driver=PacedDriver(timeline, release),
            sleeper=_controlling_sleeper(timeline, sleeps, release, release_at=4),
            heartbeat_min=heartbeat_min,
        )
        _run(world)

        verbs = [entry[0] for entry in timeline]
        # Three touches landed during the session — each after a sleep of the
        # configured interval — and none after it.
        assert verbs.count("heartbeat") == 3, verbs
        assert sleeps[:3] == [interval, interval, interval], sleeps
        assert interval == heartbeat_interval_s(world.settings), interval
        # The touches sit between the spawn and the report: the session is
        # when the lease is paced.
        spawn_at = verbs.index("spawn")
        report_at = verbs.index("report_branch_state")
        assert set(verbs[spawn_at + 1 : report_at]) <= {"heartbeat", "sleep"}, verbs
        assert any(
            verbs[i] == "heartbeat" and spawn_at < i < report_at for i in range(len(verbs))
        ), verbs


# --------------------------------------------------------------------------
# Acceptance 4: the protocol's next_task surfaces refusals by name
# --------------------------------------------------------------------------


def _corrupt_flags(board_file: Path, key: str) -> None:
    """Damage one card's `flags` column — test scaffolding on the test board
    (CLAUDE.md: tests build their own file). The pick's scan reads the `flags`
    of the `ready` cards; text that will not parse refuses the whole queue
    `MALFORMED_COLUMN` (docs/06 `next_task` row, KBN-50).
    """

    con = sqlite3.connect(board_file)
    try:
        con.execute("UPDATE cards SET flags = ? WHERE key = ?", ("{oops", key))
        con.commit()
    finally:
        con.close()


def test_next_task_surfaces_board_refusals_by_name(
    played: dict[str, object], call: Callable[[list[str]], tuple[int, dict[str, object], str]]
) -> None:
    """Over the real door — `DoorBoard`, the double that carries the whole
    protocol the way the production MCP client will: `NO_TASK` is the ordinary
    answer (the protocol method answers `None`, never a refusal), and a damaged
    column arrives as a `BoardRefusal` naming every damaged row the pick read
    (picture 2's reading: the method returns the claim or `None`, and the
    shipped `unwrap_pick` is what checks the code).
    """

    code, _body, err = call(["agent", "add", "wrapper-dev", "--project", PROJECT, "--level", "2"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", "wrapper-dev"])
    assert code == 0, f"the board refused to mint a token: {err}"
    door = DoorBoard(str(body["token"]))

    # (a) The ordinary empty queue: the door answers the NO_TASK body, and the
    # protocol method turns it into `None` — the answer the loop backs off on.
    raw = asyncio.run(door._call("next_task", {"project": PROJECT}))
    assert raw["error"]["code"] == NO_TASK, raw
    assert asyncio.run(door.next_task(PROJECT)) is None, "NO_TASK arrived as a refusal"

    # (b) A ready card whose flags column will not parse: the pick refuses,
    # and the refusal surfaces by name with the damaged row named — never the
    # empty queue the board could not read.
    code, card_body, err = call(
        ["card", "add", "--project", PROJECT, "--actor", "llipox", "--title", "a damaged card"]
    )
    assert code == 0, f"the board refused the card: {err}"
    key = str(card_body["key"])
    for stage, reason in (("refinement", "spec"), ("ready", "shaped")):
        code, _moved, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the move to {stage}: {err}"
    _corrupt_flags(Path(str(played["board"])), key)
    with pytest.raises(BoardRefusal) as raised:
        asyncio.run(door.next_task(PROJECT))
    assert raised.value.code == "MALFORMED_COLUMN", raised.value
    assert raised.value.details == {
        "malformed": [{"card": key, "column": "flags"}],
        "count": 1,
    }, raised.value.details


# --------------------------------------------------------------------------
# The refusal the host settings own: a config that names no project
# --------------------------------------------------------------------------


def test_a_loop_that_names_no_project_is_refused(tmp_path: Path) -> None:
    """A pick that named no project would guess which queue to read (docs/06
    `next_task`'s M1 amendment), and no default stands in for one
    (CLAUDE.md: never defaulting a missing project) — the loop refuses loudly
    before it polls, and the refusal names the key.
    """

    world = _world(tmp_path, bodies=[PICK_BODY], project="")

    async def drive() -> LoopError | None:
        try:
            await run_loop(world.board, world.settings, driver=world.driver)
        except LoopError as exc:
            return exc
        return None

    refusal = asyncio.run(drive())
    assert refusal is not None, "a config naming no project was not refused"
    assert "WorkerSettings.project" in str(refusal), refusal
    assert world.timeline == [], "the loop polled before refusing"


# --------------------------------------------------------------------------
# KBN-89: the spawn's model rides the settings chain
# --------------------------------------------------------------------------


def test_the_cycle_injects_the_resolved_model_into_the_spawn(tmp_path: Path) -> None:
    """KBN-89: the cycle resolves the per-stage override through the injected
    reader before it builds the SpawnRequest, and the spawn carries it. The
    reader answers the settings body naming `models.in_progress`; the stand-in
    driver's kept request carries the resolved model — the wiring the driver
    test's command-line proof rides."""

    reader = _model_reader("claude-cycle-override")
    world = _world(tmp_path, bodies=[PICK_BODY], stage_model_reader=reader)
    _run(world)

    request = world.driver.requests[0]
    assert request.model == "claude-cycle-override", request.model


def test_a_loop_that_composes_no_settings_reader_is_refused(tmp_path: Path) -> None:
    """KBN-89: a cycle that composes no settings reader would spawn every card
    without the per-stage override silently — the loud refusal is the shape the
    wrapper keeps (the no-project refusal's). The loop refuses before it polls,
    and the refusal names the external."""

    world = _world(tmp_path, bodies=[PICK_BODY])

    async def drive() -> LoopError | None:
        try:
            await run_loop(world.board, world.settings, driver=world.driver)
        except LoopError as exc:
            return exc
        return None

    refusal = asyncio.run(drive())
    assert refusal is not None, "a cycle composing no reader was not refused"
    assert "stage_model_reader" in str(refusal), refusal
    assert world.timeline == [], "the loop polled before refusing"


# --------------------------------------------------------------------------
# KBN-80 review round 2: duty 4's guarantee, the refused renewal, the boundary
# --------------------------------------------------------------------------


def test_the_tail_failure_still_closes_the_attempt(tmp_path: Path) -> None:
    """Duty 4's guarantee on the tail-failure path (KBN-80 round 2's reading,
    built): the session answered and the origin declines the push — the task
    ends with the `GitError` (the fact propagates after the close), and the
    fallback debrief was posted anyway. The debrief on the timeline is also
    the proof the worktree still stood when the close ran: a close whose
    `changed_files` read found the worktree gone would have raised before
    filing. No branch state was reported the push did not produce (KBN-76's
    rule), and the cleanup followed the close (docs/07).
    """

    world = _world(tmp_path, bodies=[PICK_BODY])
    _reject_pushes(world.origin)

    async def drive() -> GitError | None:
        task = asyncio.create_task(
            run_loop(
                world.board,
                world.settings,
                driver=world.driver,
                sleeper=world.sleeper,
                stage_model_reader=world.stage_model_reader,
            )
        )
        try:
            await asyncio.wait_for(task, timeout=_DEADLINE_S)
        except GitError as exc:
            return exc
        return None

    error = asyncio.run(drive())
    assert error is not None, (
        "the tail fact did not propagate — the loop swallowed the refused push"
    )
    verbs = [entry[0] for entry in world.timeline]
    # A state it did not produce is never reported (KBN-76): the push failed.
    assert "report_branch_state" not in verbs, verbs
    # Duty 4 fulfilled on the tail failure: the fallback debrief was posted,
    # after the session answered, class `other` (the session exited clean).
    assert verbs.count("post_debrief") == 1, verbs
    assert verbs.index("post_debrief") > verbs.index("spawn"), verbs
    assert world.timeline[verbs.index("post_debrief")] == (
        "post_debrief",
        ATTEMPT_ID,
        "other",
    ), world.timeline
    # The cleanup followed the close: the clean worktree is removed (docs/07).
    assert not world.worktree.exists(), "the worktree was left behind"


def test_a_refused_renewal_ends_the_task_with_itself(tmp_path: Path) -> None:
    """The leg `_session`'s docstring promises: a renewal the board refuses —
    the door's `STALE_LEASE` body for a dead lease (docs/06 `heartbeat`: "A
    dead lease is `STALE_LEASE`, not a renewal") — surfaces as `BoardRefusal`
    and ends the task with it, never a silent renewal. The session is released
    only once the renewal has been attempted (the board's hook), so the
    refused renewal is the fact under test and not a race against the
    session's end. The drive settles on whichever of {the task, the debrief
    event} completes first: in the promised world the task ends with the
    refusal and the cycle never reaches a close; a swallowed refusal would
    let the cycle run past it and the debrief would land — the test fails
    fast on the swallow (the owner's mutation showed the suite must catch
    it), not at the deadline.
    """

    renewed = threading.Event()
    timeline: list[Any] = []
    world = _world(
        tmp_path / "stale",
        bodies=[PICK_BODY],
        timeline=timeline,
        driver=PacedDriver(timeline, renewed),
        heartbeat_body=STALE_LEASE_BODY,
        heartbeat_hook=renewed.set,
    )

    async def drive() -> BoardRefusal:
        task = asyncio.create_task(
            run_loop(
                world.board,
                world.settings,
                driver=world.driver,
                sleeper=world.sleeper,
                stage_model_reader=world.stage_model_reader,
            )
        )
        closed = asyncio.ensure_future(world.board.closed.wait())
        try:
            done, _pending = await asyncio.wait(
                {task, closed},
                timeout=_DEADLINE_S,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if closed in done:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                raise AssertionError(
                    "the refused renewal was swallowed: the cycle ran past it "
                    "and the debrief landed"
                )
            assert task in done, "the loop neither ended the task nor reached a close in time"
            try:
                ended = await task
            except BoardRefusal as exc:
                return exc
            raise AssertionError(f"the task ended without the refused renewal: {ended!r}")
        finally:
            closed.cancel()

    refusal = asyncio.run(drive())
    assert refusal.code == "STALE_LEASE", refusal
    assert refusal.details == {"lease_expires_at": "2026-12-17T12:00:00+00:00"}, refusal.details
    # The renewal was attempted: the board was asked, and its refusal is the
    # fact the task ended with.
    assert ("heartbeat", ATTEMPT_ID) in world.timeline, world.timeline
    # The cycle's cleanup ran on the way out (the session's worktree, clean,
    # is removed).
    assert not world.worktree.exists(), "the worktree was left behind"


def test_a_failure_before_the_session_answers_files_no_close(tmp_path: Path) -> None:
    """The boundary corner (KBN-80 round 2's reading, named one narrow): the
    driver's own failure — the session never answered — files nothing. The
    debrief's content is the session's exit code, its changed files and its
    parsed usage, and none of those facts exist yet; the task ends with the
    driver's failure, no close ran, and the attempt is left to the board's
    own backstop (docs/05: housekeeping expires the lease, applies the
    timeout routing). The cleanup still ran: the worktree is the wrapper's
    to own (docs/05 duty 1).
    """

    timeline: list[Any] = []
    world = _world(
        tmp_path / "boundary",
        bodies=[PICK_BODY],
        timeline=timeline,
        driver=RefusingDriver(timeline),
    )

    async def drive() -> DriverError | None:
        task = asyncio.create_task(
            run_loop(
                world.board,
                world.settings,
                driver=world.driver,
                sleeper=world.sleeper,
                stage_model_reader=world.stage_model_reader,
            )
        )
        try:
            await asyncio.wait_for(task, timeout=_DEADLINE_S)
        except DriverError as exc:
            return exc
        return None

    error = asyncio.run(drive())
    assert error is not None, "the driver's failure did not propagate"
    verbs = [entry[0] for entry in timeline]
    assert "spawn" in verbs, verbs  # the spawn was attempted
    # The boundary: the session never answered, so no close ran.
    assert "report_branch_state" not in verbs, verbs
    assert "post_debrief" not in verbs, verbs
    assert not world.worktree.exists(), "the worktree was left behind"