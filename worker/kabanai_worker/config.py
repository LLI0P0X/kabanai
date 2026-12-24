"""Host-side settings for the runner wrapper (docs/05-runner, docs/07-layout).

The wrapper is the agent host's process. It never opens the board DB (docs/09:
MCP + HTTPS only), and the board stores no git-host field and exposes no read
that answers a project's git namespace — so the operational constants the git
duty needs live here, host-side, as a closed model. The docs name no config
door for the wrapper — docs/09's config philosophy is the server's settings
model — so the host-side reading is the one KBN-76 open point 2 records,
chosen over importing the server package (which would couple the two and
still could not reach a per-project value without the DB), or a duplicated
server model (two sources of truth).

No magic numbers (AGENTS.md): every constant is a named key with a default
here, never a literal in a service. The model is closed (`extra="forbid"`) so
an unknown key fails loudly instead of being ignored.

`branch_prefix` and `default_branch` mirror the board's per-project
`git.branch_prefix` / `git.default_branch`. That duplication is the recorded
trade-off (KBN-76 open point 2): the host declares its own namespace, and the
board's `link_branch` check is what keeps it honest — a branch outside the
project's namespace is refused `ILLEGAL_MOVE`, so a host that drifts from the
board fails loudly at the link rather than silently.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

CLOSED: ConfigDict = {"extra": "forbid"}

#: Where the host declares its wrapper settings, when it does so at all.
DEFAULT_CONFIG_PATH = "~/.kabanai/config.toml"
CONFIG_PATH_ENV = "KABANAI_WORKER_CONFIG"


class GitSettings(BaseModel):
    """The git duty's operational constants (docs/05-runner duty 1, docs/07).

    `repo_cache_dir` is the per-host clone cache root; the per-project clone is
    `<repo_cache_dir>/<project>.git` (docs/07-layout). `worktree_dir` is the
    directory under it that holds the per-attempt worktrees,
    `<repo_cache_dir>/<worktree_dir>/<KEY>-<attempt6>/`: docs/07's execution
    layout names `worktrees/<KEY>-<attempt6>/`, and the wrapper reads
    `<attempt6>` as the attempt id's first six characters. `branch_prefix` and
    `default_branch` mirror the board's `git.*` settings. `git_hosts` maps a
    project name to its git-host URL — the remote the clone is made against;
    the board stores no such field, so the host declares it.
    """

    model_config = CLOSED
    repo_cache_dir: str = "~/.kabanai/repos"
    worktree_dir: str = "worktrees"
    branch_prefix: str = "kaban"
    default_branch: str = "main"
    git_hosts: dict[str, str] = {}


class DriverSettings(BaseModel):
    """The session-driver duty's host-side constants (docs/05 duty 3, KBN-78).

    `name` is the driver selection docs/05 names — the per-runner TOML
    `driver` key, snapshotted into `agents.driver` by the control plane (out
    of KBN-78's scope, and no read answers the driver today: `whoami` does
    not present it). The wrapper reads the selection from here under the
    KBN-76 open-point-2 reading — the host declares its own copy, because the
    wrapper never opens the board DB and no board read carries the driver
    (KBN-78 open point 3). v1 ships the `claude-code` path only;
    `custom:<path>` is deferred (docs/05) and `driver.select_driver` refuses
    it loudly rather than guessing.

    `claude_bin` is the reference driver's executable — the demo ran bare
    `claude` off PATH; the host may name another, and the tests point it at a
    stand-in CLI script (KBN-78 open point 6's proof shape).

    `allowed_tools` and `permission_mode` are the permission profile docs/05's
    driver inputs name (KBN-80 picture 5): the loop builds the driver's
    `PermissionProfile` from them. The defaults are the shapes the docs and
    the walked precedent carry — `allowed_tools` the list docs/05's per-runner
    TOML example names, `permission_mode` the demo's walked `acceptEdits`
    (`demo/session.sh`, the only walked precedent; the docs name no mode) —
    and the host may declare another (KBN-76 open-point-2's reading: the host
    declares its own copy).
    """

    model_config = CLOSED
    name: str = "claude-code"
    claude_bin: str = "claude"
    allowed_tools: list[str] = ["Bash", "Read", "Edit", "Write", "mcp__kabanai__*"]
    permission_mode: str = "acceptEdits"


class BoardSettings(BaseModel):
    """The board door the spawned session points at (docs/05 duty 3, KBN-78).

    `mcp_url` is the board's MCP door URL — the server's `serving.origin`
    plus `serving.mcp_path`, mirrored host-side under the KBN-76 open-point-2
    reading (the wrapper never reads the server's config, and the board stores
    no serving field for it to read). `token` is the runner's scoped bearer:
    the demo's walked shape carries it in the emitted `.mcp.json` header at
    mode 600, and docs/05 duty 3 puts it in the session env too (KBN-78 open
    point 8). Both default empty and the driver refuses a spawn that names
    neither — a config pointing nowhere is the silent fallback the contract
    forbids, so the refusal is the host's to fix, not the driver's to guess.
    """

    model_config = CLOSED
    mcp_url: str = ""
    token: str = ""


class WorkerSettings(BaseModel):
    """The wrapper's host-side settings surface (docs/09 Worker-side constants).

    Distinct from the server's `SystemSettings`: this is the agent host's own
    config, read by the wrapper process, which holds no database.

    `heartbeat_min` mirrors the board's `worker.heartbeat_min` (docs/09: the
    `worker.*` keys belong to the wrapper) under the KBN-76 open-point-2
    reading: the wrapper does not import the server package, so the host
    declares its own copy and the heartbeat duty reads it here. No board read
    checks the two against each other — a host that drifts past the lease TTL
    finds out when its lease expires between touches. `runs_dir` is the root
    docs/05 duty 5 names: transcripts land at
    `<runs_dir>/<date>/<card>-<attempt>.jsonl` on the agent host's local disk,
    never inside the board DB (docs/09).

    `board` and `driver` (KBN-78) are the session-spawn duty's host-side
    groups: the door the session's MCP config points at, the scoped bearer,
    the selected driver and its executable — each a host-declared mirror of
    what the wrapper needs and the board does not answer (KBN-76 open
    point 2's reading, recorded again by KBN-78 open points 3 and 8).

    `project` (KBN-80 picture 5) names the project the daemon serves:
    `GitDuty` takes it in its constructor and the loop polls `next_task` for
    it. Empty means the host declared nothing, and the loop refuses loudly —
    a pick that named no project would guess which queue to read (docs/06
    `next_task`'s M1 amendment), and no default stands in for one
    (AGENTS.md: never defaulting a missing project). One project per daemon:
    a second project is a second config.

    `idle_backoff_s` mirrors the board's `worker.idle_backoff_s` (docs/09
    Worker-side constants: wrapper-owned, default 300) under the KBN-76
    open-point-2 reading — the host declares its own copy, and the loop backs
    off on `NO_TASK` by it (KBN-80 picture 5).
    """

    model_config = CLOSED
    git: GitSettings = GitSettings()
    board: BoardSettings = BoardSettings()
    driver: DriverSettings = DriverSettings()
    project: str = ""
    heartbeat_min: int = 10
    idle_backoff_s: int = 300
    runs_dir: str = "~/.kabanai/runs"


def load_settings(path: str | None = None) -> WorkerSettings:
    """Resolve the host config file over the built-in defaults.

    The path is the argument, else `KABANAI_WORKER_CONFIG`, else
    `DEFAULT_CONFIG_PATH`. A file that does not exist yields the defaults — the
    host may declare nothing and still run. The file is TOML whose top-level
    keys are the model's groups (`[git]`) and its scalars (`heartbeat_min`,
    `runs_dir` — TOML places a scalar before any table, and a scalar set inside
    a table is refused by the closed model), validated against the closed model
    so a typo or a misplaced key fails loudly.
    """

    resolved = path or os.environ.get(CONFIG_PATH_ENV) or DEFAULT_CONFIG_PATH
    file_layer: dict[str, Any] = {}
    candidate = Path(resolved).expanduser()
    if candidate.is_file():
        with candidate.open("rb") as handle:
            file_layer = tomllib.load(handle)
    return WorkerSettings.model_validate(file_layer)