"""The runner wrapper's runner loop (docs/09 Worker runner, docs/05 contract).

The composition itself: the cycle docs/09's Worker runner passage names — poll
the board (`next_task`), work the card through the duties that landed in KBN-76
through KBN-79, and repeat — with the idle backoff `worker.idle_backoff_s` and
the lease paced at `worker.heartbeat_min`. This is a function entry
(`run_loop`), not a console script: the deployment shape (systemd unit /
user-level launcher, docs/09) is a separate concern, and the production MCP
client over the board's HTTP door is owed (KBN-80's pictures 3 and 8) — the
loop takes the `BoardClient` injected, the way every duty's tests do.

The readings this module records (KBN-80's pictures, one narrow each):

* **The order is forced, not nominal (picture 1).** docs/09's pipeline lists
  skills sync before `next_task` -> clone fetch + worktree, but
  `sync_project_skills` writes into the attempt worktree — which exists only
  after `GitDuty.prepare`, which exists only after `next_task` names the card.
  docs/05's duty list is not temporal, so docs/09's order is nominal; the
  forced real order the cycle keeps — and what the test asserts — is
  `next_task` -> prepare -> skills sync -> prompt -> spawn -> push + report ->
  close -> cleanup. The tail composes the git duty's parts (`push_branch`,
  `report_branch_state`, `cleanup_worktree`) rather than `GitDuty.finish`:
  docs/09 orders push + report before the guaranteed close, and `close.py`
  contracts the close before KBN-76's cleanup removes or stashes the worktree
  — `finish` bundles the cleanup inside the push + report leg, and the loop's
  order forbids that bundle here.

* **NO_TASK is the ordinary answer (picture 2).** The board answers an empty
  queue (and the cap-filtered queue) `NO_TASK`; `board.unwrap_pick` turns that
  body into `None`, and the cycle backs off `settings.idle_backoff_s` — read
  from the host config, never a literal — and polls again. Every other
  refusal (`MALFORMED_COLUMN` among them) surfaces as `BoardRefusal` and ends
  the task with it: a pick the board could not read is never an empty queue it
  could (docs/06 `next_task` row, KBN-50).

* **The spawn runs off the event loop; the lease is renewed beside it
  (picture 4).** `SessionDriver.spawn` is a blocking `def` (a subprocess), so
  the cycle runs it with `asyncio.to_thread` and paces `renew_lease` in a
  concurrent task by `heartbeat_interval_s(settings)` — the loop being
  heartbeat.py's first reader (KBN-77) — until the session answers. The
  sleeper is injectable (`Sleeper`) so no test sleeps for real.

* **The stop is cancellation (picture 8).** The daemon runs until its task is
  cancelled — the launcher's stop (a systemd unit stop cancels the task;
  `asyncio.run` cancels pending tasks on KeyboardInterrupt). The loop catches
  nothing: a refusal or a duty failure propagates and ends the task with it
  (AGENTS.md: no silent fallback — a loop that swallowed a refusal and kept
  polling would hide the single fact an operator could act on, and `close.py`
  forbids a loop-side retry of a refused close).

* **Grant acquisition is outside the cycle (picture 7).** docs/09's pipeline
  names no merge step; the merge executor (KBN-79) is handed its contract. The
  production path by which the loop comes to hold a grant is owed — recorded
  here as owed, not built (KBN-79's board.py note, KBN-78 open point 1).

* **Duty 4's guarantee is anchored to the session's answer (KBN-80 round 2's
  reading, built).** docs/05 duty 4: "on any exit, if no debrief was posted,
  the wrapper posts one itself … A session must never end without an attempt
  closure." Where the session has answered, the cycle keeps that promise on
  any tail exit: push + report run inside a `try` whose `finally` files the
  guaranteed close with the result in hand — the close runs while the
  worktree still stands (the cycle's cleanup follows), and the tail fact
  propagates after it, chained under any refusal the close itself meets
  (`close.py` forbids a wrapper-side retry). The boundary, one narrow: a
  failure BEFORE the session answers — prepare, the sync, the prompt read,
  the driver's own failure — files nothing: the debrief's content is the
  session's exit code, its changed files and its parsed usage, and none of
  those facts exist yet. The attempt stays `leased` and the closure path is
  the board's own backstop — housekeeping expires the lease and applies the
  timeout routing (docs/05). The refused-renewal corner lands in the same
  backstop: the task ends with the board's refusal (`_session`'s promise,
  pinned by tests/test_wrapper_loop.py — a dead lease is `STALE_LEASE`, not
  a renewal, docs/06 `heartbeat`), and docs/06's own words cover the attempt:
  the row is still `leased` until the sweep flips it.

* **The spawn's model rides the settings chain (KBN-89).** docs/10's M4 line
  promises per-stage model config applied when spawning sessions; the cycle
  resolves the override before it builds the SpawnRequest — one read of the
  project's deep-merged settings through the board's settings door
  (`GET /projects/{ref}/settings`, docs/09's chain), the override extracted
  from the answer (`models.in_progress` — the stage the wrapper's spawn rides;
  the claim moved the card there). The read is injectable (picture 3's
  constraint): the loop takes it like its other externals (driver, sleeper),
  and a composition that supplies no reader is refused loudly at the start —
  never a cycle that spawns every card without the override silently. The
  production composition of the read (the authenticated HTTPS GET, with the
  door URL the host declares) is owed the way every board read's is
  (KBN-80 picture 3); the tests stand the real door in-process over it.

* **What the cycle does not carry.** The emitted MCP config's cleanup with the
  attempt stays owed (KBN-78 open point 2); the session stream has no v1
  consumer (open point 5); the budgets input is carried, not enforced (open
  point 4 — no host key names them); the runner's own model has no path into
  the wrapper (KBN-89 picture 1 — wiring it is not this card); `next_task`'s
  `domains` narrowing is docs/06's optional input and the cycle narrows nothing
  (the actor's own held domains apply server-side; picture 5 names three
  constants, domains is not among them).

The worktree lifecycle is the cycle's: `prepare` produces it, the `finally`
cleans it (docs/07: cleanup after attempt end — keep if uncommitted work
exists). One fact the forced order leaves carrierless, recorded as an open
question rather than papered over: docs/07's execution layout puts the stash
pointer into the debrief's `pointers.stash`, but the debrief is filed before
the cleanup runs (the close's own contract), so under this order the pointer
cleanup produces has no filing to ride — carrying it is owed, not invented.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .board import BoardClient, unwrap
from .close import guaranteed_close
from .config import WorkerSettings
from .driver import (
    PermissionProfile,
    SessionDriver,
    SpawnRequest,
    select_driver,
    to_session_result,
)
from .git import GitDuty, cleanup_worktree, push_branch
from .heartbeat import heartbeat_interval_s, renew_lease
from .skills import sync_project_skills

#: The loop's pacing hook: what the cycle sleeps between touches and polls.
#: Production is `asyncio.sleep`; a test injects a sleeper that records the
#: durations and answers at once, so no test sleeps for real (picture 4).
Sleeper = Callable[[float], Awaitable[None]]

#: The stage the wrapper's spawn rides (KBN-89's recorded reading): the wrapper
#: spawns for attempts on cards in in_progress — the claim moved them there —
#: so the per-stage model override the spawn carries is `models.in_progress`
#: (docs/09). `refinement` / `in_review` stay setting keys that apply to a
#: spawn naming those stages, which the loop does not spawn today.
SPAWN_STAGE = "in_progress"

#: The cycle's settings-chain read (KBN-89, picture 3's option (a)): the
#: project's deep-merged settings, as the board's settings door answers them —
#: `GET /projects/{ref}/settings` over the runner's bearer (docs/09's chain,
#: `projects.service.resolve`). Injected like the loop's other externals
#: (driver, sleeper); the production composition — the authenticated HTTPS GET
#: over the board's door, with the door URL the host declares — is owed the way
#: every board read's is (KBN-80 picture 3), and the tests stand the real door
#: in-process over it (tests/test_wrapper_driver.py).
SettingsReader = Callable[[str], Awaitable[dict[str, Any]]]


class LoopError(RuntimeError):
    """The loop could not start, or met a host setting it has no rule for.

    The family's failure shape (`GitError`, `DriverError`, `SkillsError`,
    `CloseError`): the failure is surfaced with what is missing, never
    swallowed into a false success. A board **refusal** is not this — it
    surfaces as `BoardRefusal` from `unwrap`, with its code and details.
    """


def _stage_model(settings: Mapping[str, Any]) -> str | None:
    """The per-stage model override the deep-merged settings name, or None.

    The answer is the board's (`projects.service.resolve`, docs/09's chain):
    the `models` group's `SPAWN_STAGE` key. A chain that named no override
    (null — the StageModels default) answers None, and the spawn passes no
    model flag of its own (KBN-89's recorded precedence).
    """

    models = settings.get("models")
    if not isinstance(models, Mapping):
        return None
    value = models.get(SPAWN_STAGE)
    return value if isinstance(value, str) else None


async def resolve_spawn_model(reader: SettingsReader, project: str) -> str | None:
    """One settings-chain read: the override the spawn rides, resolved.

    The cycle's step before it builds the SpawnRequest (KBN-89): the injected
    reader answers the project's deep-merged settings, `unwrap` turns a refusal
    into the `BoardRefusal` the wrapper surfaces with its code, and the override
    is extracted from the answer. Never a hardcoded value — the flag's value
    comes from the settings chain or nowhere (AGENTS.md).
    """

    return _stage_model(unwrap(await reader(project)))


async def _session(
    driver: SessionDriver,
    request: SpawnRequest,
    board: BoardClient,
    attempt_id: str,
    settings: WorkerSettings,
    sleeper: Sleeper,
) -> Any:
    """One session: the spawn off the event loop, the lease renewed beside it.

    docs/05 duty 6: the wrapper touches the lease at least every
    `worker.heartbeat_min` even if the agent makes no MCP calls. The driver's
    spawn blocks (a subprocess), so it runs in a worker thread
    (`asyncio.to_thread`) while the pacing task sleeps
    `heartbeat_interval_s(settings)` — the interval's first reader (KBN-77) —
    and touches `renew_lease` after each sleep, until the session answers. A
    renewal the board refuses (`STALE_LEASE`, `NOT_LEASE_HOLDER`) surfaces as
    `BoardRefusal` and ends the task with it — never a silent renewal.
    """

    async def _pace() -> None:
        interval = heartbeat_interval_s(settings)
        while True:
            await sleeper(interval)
            await renew_lease(board, attempt_id)

    spawn = asyncio.ensure_future(asyncio.to_thread(driver.spawn, request))
    pacing = asyncio.ensure_future(_pace())
    try:
        return await spawn
    finally:
        pacing.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pacing


async def _work_card(
    board: BoardClient,
    settings: WorkerSettings,
    *,
    project: str,
    duty: GitDuty,
    driver: SessionDriver,
    card_key: str,
    attempt_id: str,
    sleeper: Sleeper,
    stage_model_reader: SettingsReader,
) -> None:
    """One card's cycle, in the forced order (picture 1's reading).

    The worktree lifecycle is the cycle's: `prepare` produces it and the
    `finally` cleans it (docs/07: cleanup after attempt end) — win or lose,
    the host's directory does not strand, and uncommitted work is stashed,
    never dropped. A failure anywhere in the work phase surfaces (the task
    ends with it); the cleanup still runs, because the attempt has ended and
    the worktree is the wrapper's to own (docs/05 duty 1). Duty 4's guarantee
    is anchored to the session's answer (the module docstring's reading):
    where the session answered, the tail `finally` closes the attempt
    whatever the tail did; where it did not, no result exists to file and the
    lease-expiry backstop is the board's.
    """

    prepared = await duty.prepare(card_key, attempt_id)
    try:
        # Duty 2: the project's skills, written into the worktree prepare made.
        await sync_project_skills(board, project, prepared.worktree)
        # Duty 3's initial prompt: the rendered 04 payload, the card id pinned
        # in its first line (docs/05 duty 3).
        payload = unwrap(await board.get_card(card_key))["payload"]
        # The spawn's model (KBN-89): the per-stage override the project's
        # settings chain names, resolved through the injected reader before the
        # request is built — never a hardcoded value.
        model = await resolve_spawn_model(stage_model_reader, project)
        request = SpawnRequest(
            prompt=payload,
            workdir=prepared.worktree,
            mcp_url=settings.board.mcp_url,
            token=settings.board.token,
            permission_profile=PermissionProfile(
                allowed_tools=tuple(settings.driver.allowed_tools),
                permission_mode=settings.driver.permission_mode,
            ),
            model=model,
        )
        result = to_session_result(
            await _session(driver, request, board, attempt_id, settings, sleeper)
        )
        # docs/09's tail: push + report, then the guaranteed close. The push
        # produces the head; the report carries the state the push actually
        # produced (KBN-76's rule — a failed push raises before the report).
        try:
            head_sha = push_branch(prepared.worktree, prepared.branch)
            unwrap(
                await board.report_branch_state(
                    card_key, prepared.branch, "pushed", head_sha
                )
            )
        finally:
            # Duties 4 and 5 — and duty 4's guarantee on the tail-failure
            # path (KBN-80 round 2's recorded reading): the session has
            # answered, so the attempt closes with the result in hand whatever
            # the tail did. The close runs while the worktree still stands (the
            # cycle's cleanup follows in the outer finally), and the tail fact
            # propagates after it — chained under any refusal the close itself
            # meets, because close.py forbids a wrapper-side retry.
            await guaranteed_close(
                board,
                settings,
                card_key=card_key,
                attempt_id=attempt_id,
                worktree=prepared.worktree,
                branch=prepared.branch,
                base=prepared.base,
                result=result,
            )
    finally:
        cleanup_worktree(prepared.clone, prepared.worktree, card_key, attempt_id)


async def run_loop(
    board: BoardClient,
    settings: WorkerSettings,
    *,
    driver: SessionDriver | None = None,
    sleeper: Sleeper = asyncio.sleep,
    stage_model_reader: SettingsReader | None = None,
) -> None:
    """The daemon's cycle (docs/09 Worker runner): poll, work, repeat.

    One project per daemon (`settings.project`, KBN-80 picture 5): a config
    that names none is refused loudly — a pick that named no project would
    guess which queue to read (docs/06 `next_task`'s M1 amendment), and no
    default stands in for one (AGENTS.md). The driver is the host config's
    selection unless one is injected; the sleeper paces the idle backoff and
    the lease touches (picture 4's reading). The settings reader (KBN-89) is
    injected like the others: a cycle that composes none is refused loudly at
    the start rather than spawn every card without the per-stage override
    silently.

    The loop runs until its task is cancelled (picture 8): it catches nothing,
    so a board refusal, a git failure or a driver failure ends the task with
    the fact that names it. `NO_TASK` is the one answer that is not a failure
    — the ordinary empty queue (picture 2): the cycle backs off
    `settings.idle_backoff_s` and polls again.
    """

    project = settings.project
    if not project:
        raise LoopError(
            "the worker settings name no project (WorkerSettings.project); the "
            "daemon serves one project per config, and a pick that named none "
            "would guess which project's queue to read (docs/06 next_task)"
        )
    if stage_model_reader is None:
        raise LoopError(
            "the cycle composes no settings reader (stage_model_reader); the "
            "per-stage model override reads through the board's settings chain "
            "(docs/09 models.in_progress), and a cycle that composed no reader "
            "would spawn every card without the override silently (KBN-89)"
        )
    selected = driver if driver is not None else select_driver(settings)
    duty = GitDuty(settings, board, project=project)
    while True:
        pick = await board.next_task(project)
        if pick is None:
            # The ordinary empty queue: back off the configured idle backoff
            # (docs/09: idle backoff `worker.idle_backoff_s`) and poll again.
            await sleeper(settings.idle_backoff_s)
            continue
        await _work_card(
            board,
            settings,
            project=project,
            duty=duty,
            driver=selected,
            card_key=str(pick["key"]),
            attempt_id=str(pick["attempt"]),
            sleeper=sleeper,
            stage_model_reader=stage_model_reader,
        )