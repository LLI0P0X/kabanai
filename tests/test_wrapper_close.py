"""KBN-77: the wrapper's guaranteed close, transcript and heartbeat (docs/05 duties 4-6).

The same shape `tests/test_wrapper_git.py` walks — **real** temporary git
repositories (a local bare origin: real git, no network, no credential) and a
**real** board reached through the board's own MCP door in-process — with the
fixtures reused from that file (`DoorBoard`, which carries the close and
heartbeat verbs the protocol grew in this card, the origin builder, the card
and git helpers). The wrapper's duties write only through the board's verbs
(`get_attempts`, `post_debrief`, `heartbeat`) and read back through the board's
own reads; the wrapper is an MCP client, never a writer into server tables
(docs/09 one-write-path).

The four acceptance items, each proven here:

* **a-dead-session-closes** — a session that exits without posting a debrief
  gets one from the wrapper: exit code, changed files against the base branch,
  usage from the agent's JSON, class `other` (and `timeout` when the session
  timed out);
* **the-first-debrief-wins** — an agent's own richer debrief is never replaced:
  the wrapper posts nothing over a closed attempt (docs/05, as amended by this
  card: the board carries no append path, so the auto fields ride on the
  wrapper's own filing, made only while the attempt still reads `leased`);
* **transcript-is-a-pointer** — raw session output lands at
  `runs/<date>/<card>-<attempt>.jsonl` and the path lands in `pointers`, never
  inside the board DB;
* **heartbeat-renews** — the wrapper renews a quiet agent's lease, and the
  server still holds no git and no session (`tests/test_no_git.py` runs beside
  this file in the acceptance's verify command).

Plus the two readings the card records as open points: the refused auto close
surfaces its named code and leaves the attempt `leased` with no wrapper-side
retry (the card's question, 06-conventions KBN-59), and the heartbeat interval
has its first reader in the host-side mirror key (open point 2).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from kabanai_worker.board import BoardRefusal
from kabanai_worker.close import CloseResult, SessionResult, guaranteed_close
from kabanai_worker.config import GitSettings, WorkerSettings
from kabanai_worker.git import GitDuty
from kabanai_worker.heartbeat import heartbeat_interval_s, renew_lease
from test_wrapper_git import PROJECT, CliCall, DoorBoard, _card, _git, _make_origin

AGENT = "wrapper-dev"

#: Raw session output the transcript duty saves (jsonl-shaped, like a driver's).
_TRANSCRIPT = '{"type":"system","subtype":"init"}\n{"type":"result","subtype":"success"}\n'


@dataclass
class Env:
    """One test's world: the board walk, a real git origin, the wrapper, and
    the host's transcript root."""

    call: CliCall
    board: DoorBoard
    duty: GitDuty
    origin: Path
    cache_dir: Path
    runs_dir: Path
    board_file: Path
    settings: WorkerSettings


@pytest.fixture
def env(played: dict[str, object], call: CliCall, tmp_path: Path) -> Env:
    """The kaban project (from `played`), the agent the wrapper acts as, a real
    origin, a transcript root under the test's temp dir, and the duties wired
    to the in-process door.
    """

    code, _body, err = call(["agent", "add", AGENT, "--project", PROJECT, "--level", "2"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", AGENT])
    assert code == 0, f"the board refused to mint a token: {err}"
    token = str(body["token"])
    origin = _make_origin(tmp_path)
    cache_dir = tmp_path / "cache"
    runs_dir = tmp_path / "runs"
    settings = WorkerSettings(
        git=GitSettings(repo_cache_dir=str(cache_dir), git_hosts={PROJECT: str(origin)}),
        runs_dir=str(runs_dir),
    )
    board = DoorBoard(token)
    duty = GitDuty(settings, board, project=PROJECT)
    return Env(
        call=call,
        board=board,
        duty=duty,
        origin=origin,
        cache_dir=cache_dir,
        runs_dir=runs_dir,
        board_file=Path(str(played["board"])),
        settings=settings,
    )


def _claim(env: Env, title: str) -> tuple[str, str, str]:
    """One more card, moved to `ready` the way a shaped card arrives there
    (docs/02: backlog → refinement → ready), claimed by the wrapper's agent:
    the key, the attempt id, and the lease stamp the claim set.
    """

    key = _card(env.call, title)
    for stage, reason in (("refinement", "spec"), ("ready", "shaped")):
        code, _body, err = env.call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the move to {stage}: {err}"
    code, body, err = env.call(["attempt", "claim", key, "--actor", AGENT])
    assert code == 0, f"the board refused the claim: {err}"
    return key, str(body["attempt"]), str(body["lease_expires_at"])


def _session_works(worktree: Path, key: str) -> None:
    """The session commits one file and leaves another uncommitted — the two
    legs of the changed-files computation (docs/05 duty 4: `git status/diff`
    against the base branch).
    """

    (worktree / "committed.txt").write_text("the session's commit\n", encoding="utf-8")
    _git(["add", "committed.txt"], cwd=worktree)
    _git(["commit", "-q", "-m", f"kaban({key}): the session's commit"], cwd=worktree)
    (worktree / "uncommitted.txt").write_text("half-finished\n", encoding="utf-8")


async def _close(
    env: Env, key: str, attempt_id: str, result: SessionResult
) -> tuple[Any, CloseResult]:
    """Prepare the attempt's worktree, run the session's work over it, then run
    the wrapper's guaranteed close — the order the runner loop (KBN-80,
    `loop.py`) keeps: close before cleanup, so the close sees the worktree as
    the session left it.
    """

    prepared = await env.duty.prepare(key, attempt_id)
    _session_works(prepared.worktree, key)
    close = await guaranteed_close(
        env.board,
        env.settings,
        card_key=key,
        attempt_id=attempt_id,
        worktree=prepared.worktree,
        branch=prepared.branch,
        base=prepared.base,
        result=result,
    )
    return prepared, close


# --------------------------------------------------------------------------
# Acceptance 1: a-dead-session-closes
# --------------------------------------------------------------------------


def test_a_dead_session_gets_the_wrapper_debrief(env: Env) -> None:
    """A session that exits without posting a debrief gets one from the
    wrapper: exit code, changed files against the base branch, usage from the
    agent's JSON, class `other` — and the routing lands with it.
    """

    key, attempt_id, _claimed = _claim(env, "upload retry mechanism")

    async def walk() -> tuple[Any, CloseResult]:
        return await _close(
            env,
            key,
            attempt_id,
            SessionResult(
                exit_code=1,
                usage={
                    "input_tokens": 41200,
                    "output_tokens": 7800,
                    "cost_usd": 0.62,
                    "seconds": 640,
                },
                transcript=_TRANSCRIPT,
            ),
        )

    prepared, close = asyncio.run(walk())

    assert close.posted is True, "the wrapper did not post the guaranteed close"
    assert close.failure_class == "other"
    history = asyncio.run(env.board.get_attempts(key))["attempts"]
    assert len(history) == 1, history
    entry = history[0]
    assert entry["attempt"] == attempt_id
    assert entry["status"] == "failed"
    assert entry["outcome"] == "failure"
    assert entry["failure_class"] == "other"
    summary = str(entry["summary"])
    # The exit code and the usage from the agent's JSON are in the debrief.
    assert "session exited 1" in summary, summary
    assert "41200" in summary and "7800" in summary, summary
    assert "0.62" in summary and "640" in summary, summary
    pointers = entry["pointers"]
    # The changed files against the base branch: the commit and the loose file.
    assert set(pointers["files"]) == {"committed.txt", "uncommitted.txt"}, pointers
    assert pointers["branch"] == prepared.branch
    assert pointers["transcript"] == str(close.transcript_path)
    # The `{"auto": true}` marker rides on the wrapper's own filing (docs/05,
    # as amended by KBN-77): a reader can tell a wrapper close from an agent's.
    assert pointers["auto"] is True, pointers
    # The routing landed with the close: class `other` sends the card to `ready`
    # (02-routing) — read back through the board's own read.
    raw = asyncio.run(env.board._call("get_card_raw", {"card_key": key}))
    assert raw["stage"] == "ready", raw


def test_a_timed_out_session_closes_as_timeout(env: Env) -> None:
    """Duty 4's other class: a session that ran into its time budget closes
    as `timeout`, and the summary says so.
    """

    key, attempt_id, _claimed = _claim(env, "retry streaming upload")

    async def walk() -> CloseResult:
        prepared = await env.duty.prepare(key, attempt_id)
        return await guaranteed_close(
            env.board,
            env.settings,
            card_key=key,
            attempt_id=attempt_id,
            worktree=prepared.worktree,
            branch=prepared.branch,
            base=prepared.base,
            result=SessionResult(exit_code=124, timed_out=True),
        )

    close = asyncio.run(walk())

    assert close.posted is True
    assert close.failure_class == "timeout"
    history = asyncio.run(env.board.get_attempts(key))["attempts"]
    entry = history[0]
    assert entry["failure_class"] == "timeout"
    assert "timed out" in str(entry["summary"]), entry["summary"]
    # Empty session output saves no file and carries no pointer: there is no
    # raw output to save (the recorded reading of duty 5's edge).
    assert close.transcript_path is None
    assert "transcript" not in entry["pointers"], entry["pointers"]


# --------------------------------------------------------------------------
# Acceptance 2: the-first-debrief-wins
# --------------------------------------------------------------------------


def test_the_agents_own_debrief_is_never_replaced(env: Env) -> None:
    """An agent's own richer debrief is never replaced: the wrapper posts
    nothing over a closed attempt. The board carries no append path (docs/05,
    as amended by KBN-77; 06-conventions), so the auto fields ride on the
    wrapper's own filing only — made here never, because the attempt is closed.
    """

    key, attempt_id, _claimed = _claim(env, "upload retry mechanism")
    agent_summary = "the agent's own richer debrief: the spec contradicts itself"

    async def walk() -> tuple[Any, CloseResult]:
        prepared = await env.duty.prepare(key, attempt_id)
        _session_works(prepared.worktree, key)
        # The agent files its own debrief first, through the board's own verb.
        await env.board.post_debrief(attempt_id, "spec_unclear", agent_summary, {})
        close = await guaranteed_close(
            env.board,
            env.settings,
            card_key=key,
            attempt_id=attempt_id,
            worktree=prepared.worktree,
            branch=prepared.branch,
            base=prepared.base,
            result=SessionResult(exit_code=1, transcript=_TRANSCRIPT),
        )
        return prepared, close

    _prepared, close = asyncio.run(walk())

    # The wrapper posted nothing over the agent's debrief: first wins.
    assert close.posted is False, "the wrapper posted over an agent's debrief"
    assert close.failure_class is None
    history = asyncio.run(env.board.get_attempts(key))["attempts"]
    assert len(history) == 1, history
    entry = history[0]
    assert entry["summary"] == agent_summary, f"the agent's debrief was replaced: {entry}"
    assert entry["failure_class"] == "spec_unclear", entry
    # Nothing was appended — there is no append path — and the transcript path
    # did not ride either: the closed attempt took no second filing.
    assert entry["pointers"] == {}, entry
    # Duty 5 is unconditional: the transcript was still saved on the host.
    assert close.transcript_path is not None, "the transcript was not saved"
    assert close.transcript_path.is_file(), close.transcript_path
    assert close.transcript_path.read_text(encoding="utf-8") == _TRANSCRIPT


# --------------------------------------------------------------------------
# Acceptance 3: transcript-is-a-pointer
# --------------------------------------------------------------------------


def test_the_transcript_is_a_pointer_never_a_blob(env: Env) -> None:
    """Raw session output lands in `runs/<date>/<card>-<attempt>.jsonl` and the
    path lands in `pointers` — never inside the board DB, never inline.
    """

    key, attempt_id, _claimed = _claim(env, "upload retry mechanism")
    marker = "KBN-77-RAW-OUTPUT-MARKER-do-not-store-me"
    output = "".join(f'{{"type":"line","n":{i},"marker":"{marker}"}}\n' for i in range(5))

    async def walk() -> CloseResult:
        prepared = await env.duty.prepare(key, attempt_id)
        return await guaranteed_close(
            env.board,
            env.settings,
            card_key=key,
            attempt_id=attempt_id,
            worktree=prepared.worktree,
            branch=prepared.branch,
            base=prepared.base,
            result=SessionResult(exit_code=1, transcript=output),
        )

    close = asyncio.run(walk())

    expected = env.runs_dir / date.today().isoformat() / f"{key}-{attempt_id}.jsonl"
    assert close.posted is True
    assert close.transcript_path == expected, close.transcript_path
    assert expected.is_file(), "the transcript was not saved where docs/05 names"
    assert expected.read_text(encoding="utf-8") == output
    history = asyncio.run(env.board.get_attempts(key))["attempts"]
    assert history[0]["pointers"]["transcript"] == str(expected)
    # Never inside the board DB: the raw text is nowhere in the board's file
    # (the main database and its write-ahead log alike).
    raw = env.board_file.read_bytes()
    wal = Path(str(env.board_file) + "-wal")
    if wal.exists():
        raw += wal.read_bytes()
    assert marker.encode("utf-8") not in raw, "the transcript text reached the board DB"


# --------------------------------------------------------------------------
# Acceptance 4: heartbeat-renews
# --------------------------------------------------------------------------


def test_the_wrapper_renews_a_quiet_lease(env: Env) -> None:
    """A quiet agent's lease is renewed by the wrapper: one touch of the
    `heartbeat` verb moves `lease_expires_at` to now plus the TTL and records
    `heartbeat_at` — with the agent making no MCP calls of its own.
    """

    _key, attempt_id, claimed_expires = _claim(env, "upload retry mechanism")

    body = asyncio.run(renew_lease(env.board, attempt_id))

    assert body["attempt"] == attempt_id
    assert body["heartbeat_at"] is not None, body
    beat = datetime.fromisoformat(str(body["heartbeat_at"]))
    expires = datetime.fromisoformat(str(body["lease_expires_at"]))
    # The stamp moved to now plus the agent TTL (45 min, lease.agent_ttl_min) ...
    # `heartbeat_at` is read a moment after the expiry stamp is computed, so the
    # delta is the TTL minus that moment — bounded, never exact.
    assert timedelta(minutes=44) < expires - beat <= timedelta(minutes=45), body
    # ... and it moved: the claim's stamp is behind the renewed one.
    assert expires > datetime.fromisoformat(claimed_expires), body


def test_the_heartbeat_interval_has_its_first_reader() -> None:
    """`worker.heartbeat_min`'s host mirror finally has a reader (KBN-77 open
    point 2): the duty reads the interval from the host config, and the runner
    loop (KBN-80, `loop.py`) paces `renew_lease` by what this answers.
    """

    assert heartbeat_interval_s(WorkerSettings()) == 600
    assert heartbeat_interval_s(WorkerSettings(heartbeat_min=3)) == 180


# --------------------------------------------------------------------------
# The card's recorded question: a refused close
# --------------------------------------------------------------------------


def test_a_refused_auto_debrief_surfaces_and_the_attempt_stays_leased(env: Env) -> None:
    """When the board refuses the wrapper's own close, the refusal surfaces
    with its named code and the attempt stays `leased` (06-conventions,
    KBN-59): no wrapper-side retry, no truncation. The same `attempt_id` files
    again once the cause reads — the caller's next act, not a loop in here.
    """

    key, attempt_id, _claimed = _claim(env, "upload retry mechanism")
    # A usage wide enough to breach the summary cap: the auto report is wide,
    # and the board's answer is BUDGET — never a silent trim (AGENTS.md).
    wide = {"input_tokens": 1, "pad": " ".join(f"w{i}" for i in range(1500))}

    async def walk() -> tuple[BoardRefusal | None, list[dict[str, Any]]]:
        prepared = await env.duty.prepare(key, attempt_id)
        refusal: BoardRefusal | None = None
        try:
            await guaranteed_close(
                env.board,
                env.settings,
                card_key=key,
                attempt_id=attempt_id,
                worktree=prepared.worktree,
                branch=prepared.branch,
                base=prepared.base,
                result=SessionResult(exit_code=1, usage=wide),
            )
        except BoardRefusal as exc:
            refusal = exc
        history = (await env.board.get_attempts(key))["attempts"]
        return refusal, history

    refusal, history = asyncio.run(walk())

    assert refusal is not None, "a wide auto debrief was not refused"
    assert refusal.code == "BUDGET", refusal
    # The refused debrief stores nothing: the attempt is still the wrapper's.
    entry = next(item for item in history if item["attempt"] == attempt_id)
    assert entry["status"] == "leased", entry
    assert entry["summary"] is None, entry