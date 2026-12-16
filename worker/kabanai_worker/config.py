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

No magic numbers (CLAUDE.md): every constant is a named key with a default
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
    """

    model_config = CLOSED
    git: GitSettings = GitSettings()
    heartbeat_min: int = 10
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