"""kabanai_worker — the runner wrapper (docs/05-runner contract, docs/09 layout).

The agent host's process: it owns git locally (docs/05 duty 1, landed by KBN-76)
and talks to the board as an MCP client, never opening the board DB (docs/09). At
this milestone the package exposes a **library** the later cards' runner loop
calls — the git duty (`git.GitDuty` and its helpers), the guaranteed close and
transcript (`close`, KBN-77), the heartbeat (`heartbeat`, KBN-77), the
board-client protocol (`board.BoardClient`) and the host-side settings
(`config.WorkerSettings`). A CLI entry point and the session-driver spawn are
later cards (KBN-78); the board server runs no git of this package
(tests/test_no_git.py reads `backend/`).
"""

from __future__ import annotations

from .board import BoardClient, BoardRefusal, unwrap
from .close import (
    CloseError,
    CloseResult,
    SessionResult,
    changed_files,
    guaranteed_close,
)
from .config import GitSettings, WorkerSettings, load_settings
from .git import (
    FinishResult,
    GitDuty,
    GitError,
    PrepareResult,
    branch_name,
    cleanup_worktree,
    create_worktree,
    ensure_branch,
    ensure_clone,
    fetch,
    inject_hook,
    push_branch,
    slugify,
)
from .heartbeat import SECONDS_PER_MINUTE, heartbeat_interval_s, renew_lease

__all__ = [
    "SECONDS_PER_MINUTE",
    "BoardClient",
    "BoardRefusal",
    "CloseError",
    "CloseResult",
    "FinishResult",
    "GitDuty",
    "GitError",
    "GitSettings",
    "PrepareResult",
    "SessionResult",
    "WorkerSettings",
    "branch_name",
    "changed_files",
    "cleanup_worktree",
    "create_worktree",
    "ensure_branch",
    "ensure_clone",
    "fetch",
    "guaranteed_close",
    "heartbeat_interval_s",
    "inject_hook",
    "load_settings",
    "push_branch",
    "renew_lease",
    "slugify",
    "unwrap",
]