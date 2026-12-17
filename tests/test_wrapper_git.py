"""KBN-76: the runner wrapper's git duty, proven on real repositories.

docs/05's duty 1 is git, all of it, locally — on the agent host, never on the
server. This file walks that duty end to end against **real** temporary git
repositories (a local bare origin, the shape `demo/repo.sh` builds for the M1
hand-test: real git, no network, no credential) and a **real** board reached
through the board's own MCP door in-process. The wrapper's own functions do
clone / fetch / worktree / hook / push / report; the ledger is read back through
the board's own read (`get_branch`), and the writes are the board's verbs
(`link_branch`, `report_branch_state`) — the wrapper is an MCP client, never a
writer into server tables (docs/09 one-write-path).

The four acceptance items, each proven here:

* **clone-and-worktree** — the per-project clone, the fetch before the attempt,
  and the attempt worktree from the card branch, on a real repository;
* **push-and-report** — the wrapper pushes at attempt end and reports the state
  and head sha it actually produced; a state it did not produce (a rejected
  push) is never reported;
* **branch-policy** — the branch is `kaban/<KEY>-<slug>` with a slug of at most
  four words, and an unresolved `blocked_by` card with its own branch becomes
  the base, recorded in `card_branches.base`;
* **the-server-stays-a-ledger** — `tests/test_no_git.py` (a separate file) still
  reads every shipped server module and passes; this wrapper lives in `worker/`,
  which that guard does not read, because the agent host's process is *supposed*
  to run git.

The board side (KBN-76 open point 8): `DoorBoard` is a `BoardClient` over the
board's own MCP door, in-process — the shape `tests/test_branch_ledger_read.py`
walks. A test that drives the CLI stays synchronous (the CLI runs its own event
loop), so the wrapper's async walk is reached through `asyncio.run`.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from kabanai_worker.board import unwrap_pick
from kabanai_worker.config import GitSettings, WorkerSettings
from kabanai_worker.git import GitDuty, GitError, cleanup_worktree, slugify
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

PROJECT = "kaban"
#: A synthetic attempt id; its first six characters name the worktree directory
#: (`worktrees/<KEY>-<attempt6>/`, docs/07 execution layout).
ATTEMPT_ID = "01KBN76WRAPPER000000000001"

CliCall = Callable[[list[str]], tuple[int, dict[str, object], str]]


# --------------------------------------------------------------------------
# Real git: a local bare origin, branches on it, and a rejected push
# --------------------------------------------------------------------------


def _git(args: list[str], cwd: Path) -> str:
    """Run a git command in `cwd`; the test fails loudly if it does not succeed."""

    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout


def _make_origin(tmp_path: Path) -> Path:
    """A local bare repository as the project's git host — the same shape
    `demo/repo.sh` builds: real git, no network, no credential, a `main` to base on.
    """

    repo = tmp_path / "host"
    repo.mkdir(parents=True)
    seed = repo / "seed"
    seed.mkdir()
    _git(["init", "-q", "-b", "main", str(seed)], cwd=repo)
    _git(["config", "user.email", "demo@kabanai.local"], cwd=seed)
    _git(["config", "user.name", "kabanai demo"], cwd=seed)
    (seed / "README.md").write_text("# the project the wrapper works on\n", encoding="utf-8")
    _git(["add", "README.md"], cwd=seed)
    _git(["commit", "-q", "-m", "base: the project the wrapper works on"], cwd=seed)
    origin = repo / "origin.git"
    _git(["init", "-q", "--bare", "-b", "main", str(origin)], cwd=repo)
    _git(["remote", "add", "origin", str(origin)], cwd=seed)
    _git(["push", "-q", "origin", "main"], cwd=seed)
    return origin


def _push_branch(origin: Path, branch: str, tmp_path: Path) -> None:
    """Put a branch on the origin so the wrapper's clone can fetch it and base on
    it — the stacked case (docs/07 Branch policy).
    """

    work = tmp_path / "brancher"
    _git(["clone", "-q", str(origin), str(work)], cwd=tmp_path)
    _git(["config", "user.email", "demo@kabanai.local"], cwd=work)
    _git(["config", "user.name", "kabanai demo"], cwd=work)
    _git(["branch", branch, "main"], cwd=work)
    _git(["push", "-q", "origin", branch], cwd=work)


def _reject_pushes(origin: Path) -> None:
    """A receive hook that declines every push — the failed-push leg, real git.

    This is the git-host ACL shape docs/07 names (a receive hook that refuses);
    here it stands in for a push the host will not take, so the wrapper's report
    leg is proven to stay silent when the push did not produce a state.
    """

    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)


# --------------------------------------------------------------------------
# The board side: a BoardClient over the board's own MCP door, in-process
# --------------------------------------------------------------------------


class DoorBoard:
    """A `BoardClient` over the board's own MCP door, in-process (open point 8).

    The wrapper is an MCP client; the test drives the board through its own door
    rather than a server table, so the writes are the board's verbs
    (`link_branch`, `report_branch_state`) and the read-back is `get_branch`.
    Each call sets up a door of its own, the shape `test_branch_ledger_read.py`
    walks; a fresh `Door` per call is what the one-door-per-instance rule allows.
    """

    def __init__(self, token: str) -> None:
        self.token = token

    async def _call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        origin = resolve_system_settings().serving.origin
        door = Door()
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=door.app),
            base_url=origin,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        async with door.manager.run(), Client(
            streamable_http_client(f"{origin}{door.path}", http_client=http),
            raise_exceptions=True,
        ) as client:
            answer = await client.call_tool(tool, arguments)
        assert (
            answer.structured_content is not None
        ), "a handler answer reaches the client structured"
        return dict(answer.structured_content)

    async def get_card_raw(self, card_key: str) -> dict[str, Any]:
        return await self._call("get_card_raw", {"card_key": card_key})

    async def link_branch(self, card_key: str, branch: str, base: str) -> dict[str, Any]:
        return await self._call(
            "link_branch", {"card_key": card_key, "branch": branch, "base": base}
        )

    async def report_branch_state(
        self, card_key: str, branch: str, state: str, head_sha: str | None = None
    ) -> dict[str, Any]:
        return await self._call(
            "report_branch_state",
            {"card_key": card_key, "branch": branch, "state": state, "head_sha": head_sha},
        )

    # The close and heartbeat duties' verbs (KBN-77 extended the protocol; the
    # git duty's tests above never call these — the double carries the whole
    # protocol the way the production MCP client will).

    async def get_attempts(self, card_key: str, limit: int | None = None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"card_key": card_key}
        if limit is not None:
            arguments["limit"] = limit
        return await self._call("get_attempts", arguments)

    async def post_debrief(
        self,
        attempt_id: str,
        failure_class: str,
        summary: str,
        pointers: dict[str, Any],
        suggestion: str | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "attempt_id": attempt_id,
            "failure_class": failure_class,
            "summary": summary,
            "pointers": pointers,
        }
        if suggestion is not None:
            arguments["suggestion"] = suggestion
        return await self._call("post_debrief", arguments)

    async def heartbeat(
        self, attempt_id: str | None = None, project: str | None = None
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {}
        if attempt_id is not None:
            arguments["attempt_id"] = attempt_id
        if project is not None:
            arguments["project"] = project
        return await self._call("heartbeat", arguments)

    async def get_skills(self, project: str) -> dict[str, Any]:
        # The skills duty's verb (KBN-78 extended the protocol; the double
        # carries the whole protocol the way the production MCP client will).
        # The server-side read is **owed** — docs/06 names no skill verb until
        # the skills library lands (10-M4) — so the door has no tool to call.
        # The git and close duties never reach here; KBN-78's tests answer the
        # verb with SkillsBoard over seeded rows. A call that lands here
        # surfaces the owed read, never an empty list that would read as "the
        # project has no skills".
        raise NotImplementedError(
            "the board has no skills read yet (KBN-78 open point 1: the "
            "production implementation is owed to the skills library, 10-M4)"
        )

    # The loop's verbs (KBN-80 extended the protocol; the double carries the
    # whole protocol the way the production MCP client will). Both door tools
    # exist, so both are walked through it — `next_task` through the shipped
    # `unwrap_pick` (NO_TASK is the ordinary answer, never a refusal), and
    # `get_card` the rendered payload duty 3 pins as the initial prompt.

    async def next_task(
        self, project: str, domains: list[str] | None = None
    ) -> dict[str, Any] | None:
        arguments: dict[str, Any] = {"project": project}
        if domains is not None:
            arguments["domains"] = domains
        return unwrap_pick(await self._call("next_task", arguments))

    async def get_card(self, card_key: str) -> dict[str, Any]:
        return await self._call("get_card", {"card_key": card_key})


@dataclass
class Env:
    """One test's world: the board walk, a real git origin, and the wrapper."""

    call: CliCall
    board: DoorBoard
    duty: GitDuty
    origin: Path
    cache_dir: Path


@pytest.fixture
def env(played: dict[str, object], call: CliCall, tmp_path: Path) -> Env:
    """The kaban project (from `played`), an agent the wrapper acts as, a real
    origin, and a `GitDuty` wired to the in-process door.
    """

    code, _body, err = call(["agent", "add", "wrapper-dev", "--project", PROJECT, "--level", "2"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", "wrapper-dev"])
    assert code == 0, f"the board refused to mint a token: {err}"
    token = str(body["token"])
    origin = _make_origin(tmp_path)
    cache_dir = tmp_path / "cache"
    settings = WorkerSettings(
        git=GitSettings(repo_cache_dir=str(cache_dir), git_hosts={PROJECT: str(origin)})
    )
    board = DoorBoard(token)
    duty = GitDuty(settings, board, project=PROJECT)
    return Env(call=call, board=board, duty=duty, origin=origin, cache_dir=cache_dir)


def _card(call: CliCall, title: str) -> str:
    """One more card in `kaban`, created the way a human creates one: the CLI."""

    code, body, err = call(
        ["card", "add", "--project", PROJECT, "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


# --------------------------------------------------------------------------
# The slug derivation (KBN-76 open point 4), proven on its own
# --------------------------------------------------------------------------


def test_slugify_takes_at_most_four_words_of_the_title_lowercase() -> None:
    """docs/07: "Slug from title, ≤ 4 words, lowercase." The derivation the
    wrapper implements (open point 4): lowercase, non-alphanumeric runs become one
    hyphen, leading/trailing hyphens stripped, the first four words kept.
    """

    assert slugify("Upload Retry") == "upload-retry"
    # More than four words: the first four win, the rest is dropped.
    assert slugify("add upload retry with exponential backoff") == "add-upload-retry-with"
    # Punctuation collapses; the words themselves survive.
    assert slugify("  Fix: the  'upload'  retry!  ") == "fix-the-upload-retry"
    # A title with nothing slugable yields no slug — the branch is the bare namespace.
    assert slugify("") == ""
    assert slugify("!!! ???") == ""


# --------------------------------------------------------------------------
# Acceptance 1: clone-and-worktree, on a real repository
# --------------------------------------------------------------------------


def test_the_wrapper_clones_fetches_and_worktrees_from_the_card_branch(env: Env) -> None:
    """The per-project clone, the fetch before the attempt, and the attempt
    worktree from the card branch — the wrapper's own functions, on a real repo.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> Any:
        return await env.duty.prepare(key, ATTEMPT_ID)

    prepared = asyncio.run(walk())

    # The clone is the per-project cache; it is a real repository of the origin.
    assert (prepared.clone / ".git").is_dir(), "the per-project clone was not made"
    assert prepared.clone.parent == env.cache_dir, prepared.clone
    # The attempt worktree is from the card branch, and it is on that branch.
    assert prepared.worktree.is_dir(), "the attempt worktree was not created"
    assert prepared.worktree.name == f"{key}-{ATTEMPT_ID[:6]}", prepared.worktree.name
    head = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=prepared.worktree).strip()
    assert head == prepared.branch, f"the worktree is not on the card branch: {head}"
    assert prepared.branch == f"kaban/{key}-upload-retry-mechanism", prepared.branch


# --------------------------------------------------------------------------
# Acceptance 2: push-and-report — the state and head it actually produced
# --------------------------------------------------------------------------


def test_push_reports_the_state_and_head_sha_it_produced(env: Env) -> None:
    """The wrapper pushes at attempt end and reports the state and head sha the
    push actually produced; the `prepare-commit-msg` hook added the trailer, and
    the ledger read back through `get_branch` carries the real head.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[Any, Any, dict[str, Any], str, str, str]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        # The session works: a file, committed. The hook adds the trailer.
        (prepared.worktree / "NOTES.md").write_text("the work\n", encoding="utf-8")
        _git(["add", "NOTES.md"], cwd=prepared.worktree)
        _git(["commit", "-q", "-m", f"kaban({key}): record the work"], cwd=prepared.worktree)
        msg = _git(["log", "-1", "--format=%B"], cwd=prepared.worktree)
        head = _git(["rev-parse", "HEAD"], cwd=prepared.worktree).strip()
        finish = await env.duty.finish(prepared, key, ATTEMPT_ID)
        remote = _git(["ls-remote", "origin", prepared.branch], cwd=prepared.clone)
        ledger = await env.board._call("get_branch", {"card_key": key})
        return prepared, finish, ledger, msg, head, remote

    prepared, finish, ledger, msg, head, remote = asyncio.run(walk())

    # The hook fired: the commit carries the attempt trailer (docs/07 conventions).
    assert f"Kaban-Attempt: {ATTEMPT_ID}" in msg, f"the hook did not add the trailer: {msg!r}"
    # The ledger carries the state and head the push produced — read back through
    # the board's own read, not a table.
    rows = ledger["branches"]
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["branch"] == prepared.branch, row
    assert row["state"] == "pushed", f"the ledger did not take the push: {row}"
    assert row["head_sha"] == finish.head_sha == head, (
        f"the reported head is not the real one: {row}"
    )
    assert row["base"] == "main", f"the base the ledger stored went missing: {row}"
    # The head sha is the worktree's real HEAD, and the origin carries the branch
    # at exactly that sha — the push really happened.
    assert finish.head_sha in remote, f"the origin does not carry the pushed head: {remote}"


def test_a_failed_push_reports_no_state(env: Env) -> None:
    """"A state it did not produce is never reported" (KBN-76 open point 6).

    The origin declines the push, so the wrapper surfaces the failure and reports
    nothing: the ledger keeps the `open` row `link_branch` recorded, never a
    `pushed` the push did not earn.
    """

    _reject_pushes(env.origin)
    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[Any, GitError | None, dict[str, Any]]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        (prepared.worktree / "NOTES.md").write_text("the work\n", encoding="utf-8")
        _git(["add", "NOTES.md"], cwd=prepared.worktree)
        _git(["commit", "-q", "-m", f"kaban({key}): record the work"], cwd=prepared.worktree)
        error: GitError | None = None
        try:
            await env.duty.finish(prepared, key, ATTEMPT_ID)
        except GitError as exc:
            error = exc
        ledger = await env.board._call("get_branch", {"card_key": key})
        return prepared, error, ledger

    _prepared, error, ledger = asyncio.run(walk())

    # The push failed, so the wrapper surfaced it — a silent fallback is forbidden.
    assert error is not None, "a rejected push did not raise; the wrapper swallowed the failure"
    rows = ledger["branches"]
    assert len(rows) == 1, rows
    assert rows[0]["state"] == "open", (
        f"the ledger took a state the push did not produce: {rows[0]}"
    )
    assert rows[0]["head_sha"] is None, f"the ledger carries a head no push produced: {rows[0]}"


# --------------------------------------------------------------------------
# Acceptance 3: branch-policy — naming and the stacked base
# --------------------------------------------------------------------------


def test_a_stacked_base_is_the_blocker_branch_and_is_recorded(env: Env, tmp_path: Path) -> None:
    """An unresolved `blocked_by` card with its own branch becomes the base
    (stacked), and `card_branches.base` records it (docs/07 Branch policy).
    """

    blocker = _card(env.call, "uploader interface")
    blocker_branch = f"kaban/{blocker}-uploader-interface"
    _push_branch(env.origin, blocker_branch, tmp_path)
    # The blocker carries its own branch, linked before the child is prepared.
    asyncio.run(env.board.link_branch(blocker, blocker_branch, "main"))

    child = _card(env.call, "retry streaming upload")
    code, _body, err = env.call(
        ["card", "flag", child, "--actor", "llipox", "--set", f"blocked_by={blocker}"]
    )
    assert code == 0, f"the board refused the blocked_by link: {err}"

    async def walk() -> Any:
        return await env.duty.prepare(child, ATTEMPT_ID)

    prepared = asyncio.run(walk())

    # The child's branch is cut from the blocker's branch, not the default.
    assert prepared.base == blocker_branch, (
        f"the stacked base was not the blocker's branch: {prepared.base}"
    )
    assert prepared.branch == f"kaban/{child}-retry-streaming-upload", prepared.branch
    # The ledger records the stacked base — read back through the board's read.
    ledger = asyncio.run(env.board._call("get_branch", {"card_key": child}))
    row = next(r for r in ledger["branches"] if r["branch"] == prepared.branch)
    assert row["base"] == blocker_branch, f"card_branches.base did not record the stack: {row}"


# --------------------------------------------------------------------------
# The cleanup rule (docs/07 execution layout, KBN-76 open point 7)
# --------------------------------------------------------------------------


def test_cleanup_stashes_uncommitted_work_and_keeps_the_worktree(env: Env) -> None:
    """Uncommitted work at cleanup is kept: `git stash` preserves it, a pointer to
    the stash is produced, and the worktree is kept (open point 7's reading).
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[Any, str | None]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        # The session leaves uncommitted work behind.
        (prepared.worktree / "NOTES.md").write_text("half-finished\n", encoding="utf-8")
        pointer = cleanup_worktree(prepared.clone, prepared.worktree, key, ATTEMPT_ID)
        return prepared, pointer

    prepared, pointer = asyncio.run(walk())

    assert pointer, "no stash pointer was produced for uncommitted work"
    assert prepared.worktree.is_dir(), "the worktree was removed despite uncommitted work"
    stashes = _git(["stash", "list"], cwd=prepared.clone)
    assert stashes.strip(), f"the uncommitted work was not stashed: {stashes!r}"
    status = _git(["status", "--porcelain"], cwd=prepared.worktree)
    assert not status.strip(), f"the worktree still holds uncommitted work: {status!r}"


def test_cleanup_removes_a_clean_worktree(env: Env) -> None:
    """A worktree with no uncommitted work is removed, and no pointer is produced."""

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[Any, str | None]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        pointer = cleanup_worktree(prepared.clone, prepared.worktree, key, ATTEMPT_ID)
        return prepared, pointer

    prepared, pointer = asyncio.run(walk())

    assert pointer is None, "a clean worktree produced a stash pointer"
    assert not prepared.worktree.is_dir(), "the clean worktree was not removed"