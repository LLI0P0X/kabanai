"""kabanai_worker — the runner wrapper (docs/05-runner contract, docs/09 layout).

The agent host's process: it owns git locally (docs/05 duty 1, landed by KBN-76)
and talks to the board as an MCP client, never opening the board DB (docs/09). At
this milestone the package exposes a **library** the later cards' runner loop
calls — the git duty (`git.GitDuty` and its helpers), the guaranteed close and
transcript (`close`, KBN-77), the heartbeat (`heartbeat`, KBN-77), the
session-driver spawn (`driver`, KBN-78), the skills sync (`skills`, KBN-78),
the board-client protocol (`board.BoardClient`) and the host-side settings
(`config.WorkerSettings`). The CLI entry point — the runner loop that composes
the duties — is owed (KBN-78 open point 2 records the reading); the board
server runs no git of this package (tests/test_no_git.py reads `backend/`).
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
from .config import BoardSettings, DriverSettings, GitSettings, WorkerSettings, load_settings
from .driver import (
    CLAUDE_CODE,
    CUSTOM_DRIVER_PREFIX,
    TOKEN_ENV,
    ClaudeCodeDriver,
    DriverError,
    DriverResult,
    PermissionProfile,
    SessionDriver,
    SpawnRequest,
    select_driver,
    to_session_result,
)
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
from .skills import SkillsError, SyncResult, sync_project_skills, sync_skills

__all__ = [
    "CLAUDE_CODE",
    "CUSTOM_DRIVER_PREFIX",
    "SECONDS_PER_MINUTE",
    "TOKEN_ENV",
    "BoardClient",
    "BoardRefusal",
    "BoardSettings",
    "ClaudeCodeDriver",
    "CloseError",
    "CloseResult",
    "DriverError",
    "DriverResult",
    "DriverSettings",
    "FinishResult",
    "GitDuty",
    "GitError",
    "GitSettings",
    "PermissionProfile",
    "PrepareResult",
    "SessionDriver",
    "SessionResult",
    "SkillsError",
    "SpawnRequest",
    "SyncResult",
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
    "select_driver",
    "slugify",
    "sync_project_skills",
    "sync_skills",
    "to_session_result",
    "unwrap",
]