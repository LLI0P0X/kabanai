"""The runner wrapper's session-driver duty (docs/05 duty 3, 05-session-driver).

The wrapper never assumes a specific agent CLI: a driver interface isolates it.
docs/05 fixes the interface — inputs: initial prompt, workdir, MCP config, env
(scoped token), budgets from project settings, permission profile, and the
per-stage model override the project's settings chain names (docs/09
`models.in_progress`; unset, the CLI's own default answers); outputs: result
JSON (usage, cost), transcript file path, exit status; a live stream if the CLI
supports it (`--output-format stream-json`), otherwise end-only JSON.
`claude-code` is the reference driver: `claude -p` headless, MCP config passed
on the command line. The demo walk of 2026-12-14 is this shape run by hand
(`demo/session.sh`: the prompt, `--mcp-config`, `--allowedTools`,
`--permission-mode acceptEdits`), so the contract has a walked precedent.
Custom shims for analog CLIs are **deferred** (docs/05): v1 ships the direct
`claude -p` path only, and `select_driver` refuses `custom:<path>` loudly —
a shim may adapt interfaces (config emission, usage translation, stream
framing) and must never talk to the board itself; all board interaction stays
in the wrapper.

The readings this module records (KBN-78's open points):

* **Stream and output form (open point 5).** v1 runs the end-only form
  (`--output-format json`): docs/05's output is the result JSON carrying usage
  and cost, and the demo precedent ran end-only (as text — the demo is a
  record, docs are the spec, so the output leg moves to the JSON form the docs
  name). The interface names the live stream conditionally ("if the CLI
  supports it"); the claude CLI does support `stream-json`, but no v1 consumer
  of the session stream exists — the runner loop (open point 2's reading: the
  library pieces only) is what would forward it — so the v1 direct path
  answers end-only, and stream framing stays where docs/05 puts it: a shim
  adapter, landing when a consumer or an analog does.
* **Budgets (open point 4).** docs/05 names "budgets from project settings"
  as an input and the interface carries it; the v1 implementation maps it to
  no command-line flag — no setting names a session turn/cost/time budget
  (the per-stage model config docs/10 puts at M4 is a separate input, and
  since KBN-89 the spawn carries it as the driver's model flag — a budget is
  not a model), and docs/09's sentence is the mapping: budgets go into the
  initial prompt (the MVP card payload carries the caps, docs/04), so the
  driver passes them through and does not enforce them.
* **The spawn's proof shape (open point 6).** The `claude` CLI may not exist
  in the test environment and there is no network, so the tests run the
  driver's real spawn path — the real subprocess leg, the real command line,
  the real env — against a stand-in CLI script the host config names
  (`driver.claude_bin`). The stand-in records what it was run with and answers
  the result envelope; only the CLI binary stands in.
* **The emitted MCP config and the token (open point 8).** The driver emits
  the demo's walked shape: an `.mcp.json`-shaped file at mode 600, a sibling
  of the worktree and never inside it (duty 4's changed-files read must not
  see the session's config as the session's work), carrying the door URL and
  the bearer header. The scoped token also rides the session env under
  `KABANAI_TOKEN` (docs/05 duty 3: "scoped token in env"; docs name no
  variable, so the wrapper names it in the board's `KABANAI_*` family). The
  door URL and the token are host-declared (`config.BoardSettings`): the
  wrapper never reads the server's config. The emitted file is left on the
  host (the demo left its `.mcp.json`); cleanup with the attempt is the
  runner loop's concern, owed.
* **Driver selection (open point 3).** docs/05 names the per-runner TOML
  `driver` key snapshotted into `agents.driver`; the control plane that
  writes the snapshot is out of this card's scope and no read answers the
  driver (`whoami` does not present it), so the wrapper reads the selection
  from its host config mirror (`config.DriverSettings.name`) under the KBN-76
  open-point-2 reading — the host declares its own copy.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .close import SessionResult
from .config import WorkerSettings

#: The env variable the scoped token rides in (docs/05 duty 3: "scoped token
#: in env"; docs name no variable, so the wrapper names it — the family is the
#: board's `KABANAI_*`).
TOKEN_ENV = "KABANAI_TOKEN"

#: The MCP server entry's name in the emitted config. The demo walked it, and
#: the tool vocabulary embeds it (`mcp__kabanai__*`, docs/05's per-runner
#: `allowed_tools`).
MCP_SERVER_NAME = "kabanai"

#: The emitted config's suffix. The demo's file was `.mcp.json`; the wrapper's
#: is a sibling of the worktree named after it, so one attempt's config never
#: overwrites another's.
MCP_CONFIG_SUFFIX = ".mcp.json"

#: docs/05's reference driver name — the `agents.driver` column's default.
CLAUDE_CODE = "claude-code"

#: docs/05: `driver = "claude-code" | "custom:<path>"`. The custom form is
#: deferred (v1 ships the direct path only); the prefix is what refuses it.
CUSTOM_DRIVER_PREFIX = "custom:"

#: The output form v1 runs (open point 5): docs/05's end-only result JSON.
#: The stream form (`stream-json`) is where a shim's stream framing lands.
OUTPUT_FORMAT_JSON = "json"


class DriverError(RuntimeError):
    """The driver could not spawn, or the CLI did not answer the contract.

    Surfaces the way `GitError` does (the wrapper's failure shape): the
    command and the CLI's own output travel with it, so the failure is
    diagnosable and never a false success. A session that ran and exited
    non-zero is **not** this — the exit code is a fact the result carries and
    the guaranteed close files it (docs/05 duty 4).
    """


@dataclass(frozen=True)
class PermissionProfile:
    """The permission profile docs/05's driver inputs name.

    The demo walk's shape (what acceptance item 4 pins): the allowed tools
    the session gets and nothing else — every other tool is refused rather
    than prompted for, because `-p` has no one to answer a prompt — and the
    permission mode the CLI runs under.
    """

    allowed_tools: tuple[str, ...]
    permission_mode: str


@dataclass(frozen=True)
class SpawnRequest:
    """One spawn's inputs — docs/05's driver inputs, named.

    `prompt` is the card payload (04) as the initial prompt with the card id
    pinned (duty 3); `workdir` is the attempt worktree the git duty creates;
    `mcp_url` and `token` are the host-declared board door and the runner's
    scoped bearer (open point 8); `env` are the session's extra env additions;
    `budgets` are the budgets from project settings docs/05 names — carried,
    not enforced, at v1 (open point 4); `permission_profile` is the profile
    above; `model` is the per-stage model override the project's settings
    chain names (docs/09 `models.in_progress` — the stage the wrapper's spawn
    rides), `None` when the chain named no override: the spawn then passes no
    model flag of its own and the CLI's default answers (the StageModels
    docstring's "unset = model default"). The precedence (KBN-89 picture 1):
    the stage override wins over the runner's own model — but the runner's own
    model has no path into the wrapper today, and wiring it is not this card's
    scope.
    """

    prompt: str
    workdir: Path
    mcp_url: str
    token: str
    permission_profile: PermissionProfile
    env: Mapping[str, str] = field(default_factory=dict)
    budgets: Mapping[str, Any] = field(default_factory=dict)
    model: str | None = None


@dataclass(frozen=True)
class DriverResult:
    """What the driver answered when the session ended (docs/05's outputs).

    The result JSON's usage and cost, the raw session output the transcript
    duty (docs/05 duty 5) saves, and the exit status. `to_session_result`
    maps it to the close's input contract (KBN-77).
    """

    exit_code: int
    usage: dict[str, Any] | None = None
    cost_usd: float | None = None
    transcript: str = ""


class SessionDriver(Protocol):
    """The driver interface docs/05's Session driver section fixes.

    A shim for an analog CLI may adapt interfaces — config emission, usage
    translation, stream framing — and must never talk to the board itself
    (docs/05): all board interaction stays in the wrapper. v1 ships the
    direct `claude -p` path only; the shims land when an analog is adopted.
    """

    def spawn(self, request: SpawnRequest) -> DriverResult: ...


def to_session_result(result: DriverResult) -> SessionResult:
    """The driver's answer as the close's input contract (KBN-77).

    The close's `SessionResult` carries the exit code, the usage, the
    timed-out fact and the transcript; the cost folds into the usage dict
    (the shape the close's tests already carry it in), and `timed_out` stays
    False: the v1 driver enforces no time budget (open point 4), so the fact
    is the caller's to supply when a session is killed at one.
    """

    usage: dict[str, Any] = dict(result.usage or {})
    if result.cost_usd is not None:
        usage["cost_usd"] = result.cost_usd
    return SessionResult(
        exit_code=result.exit_code,
        usage=usage or None,
        transcript=result.transcript,
    )


def _emit_mcp_config(workdir: Path, mcp_url: str, token: str) -> Path:
    """The session's MCP config, the demo's walked shape, on the host.

    A sibling of the worktree, never inside it: duty 4's changed-files read
    (`git status`) must not see the session's config as the session's work.
    Mode 600 — the demo's `.mcp.json` precedent: the file carries a bearer.
    The file is left on the host (the demo left its `.mcp.json`); cleanup
    with the attempt is the runner loop's concern, owed (open point 2).
    """

    path = workdir.parent / f"{workdir.name}{MCP_CONFIG_SUFFIX}"
    payload = {
        "mcpServers": {
            MCP_SERVER_NAME: {
                "type": "http",
                "url": mcp_url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def _parse_envelope(stdout: str, cmd: list[str]) -> dict[str, Any]:
    """The result JSON the CLI answered, or a `DriverError` naming it.

    The CLI that did not answer the contract (non-JSON output) is a driver
    failure surfaced the way `GitError` surfaces a failed git command: the
    command and the output travel with it. A session that ran and exited
    non-zero **with** a valid envelope is not this — the exit code is the
    fact the result carries.
    """

    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise DriverError(f"{' '.join(cmd)} did not answer the result JSON: {stdout}") from exc
    if not isinstance(parsed, dict):
        raise DriverError(
            f"{' '.join(cmd)} answered a JSON {type(parsed).__name__}, not the result object: "
            f"{stdout}"
        )
    return parsed


class ClaudeCodeDriver:
    """The reference driver (docs/05): `claude -p` headless.

    The demo walk of 2026-12-14 is the walked precedent for the shape: the
    prompt as `-p`'s value, the MCP config passed on the command line, the
    allowed tools and the permission mode as the demo ran them. The output
    leg is docs/05's end-only result JSON (open point 5): usage and cost are
    parsed from the envelope, and the raw stdout is the transcript duty 5
    saves. A session's own failure is not this class's failure: its exit code
    rides the result, and the guaranteed close files it (docs/05 duty 4).
    """

    def __init__(self, claude_bin: str = "claude") -> None:
        self._claude_bin = claude_bin

    def spawn(self, request: SpawnRequest) -> DriverResult:
        """Spawn the session; hand back what docs/05's outputs name.

        A refusal is a refusal (AGENTS.md): a spawn that names no board door
        or no scoped token raises `DriverError` — an MCP config pointing
        nowhere is the silent fallback the contract forbids. The CLI that
        cannot be run, and the CLI that does not answer the contract, raise
        here too, carrying the command and the output.
        """

        if not request.mcp_url:
            raise DriverError(
                "the spawn names no board door (SpawnRequest.mcp_url); the "
                "emitted MCP config would point nowhere"
            )
        if not request.token:
            raise DriverError(
                "the spawn names no scoped token (SpawnRequest.token); "
                "docs/05 duty 3 puts it in the session env"
            )
        config_path = _emit_mcp_config(request.workdir, request.mcp_url, request.token)
        cmd = [
            self._claude_bin,
            "-p",
            request.prompt,
            "--mcp-config",
            str(config_path),
            "--allowedTools",
            " ".join(request.permission_profile.allowed_tools),
            "--permission-mode",
            request.permission_profile.permission_mode,
            "--output-format",
            OUTPUT_FORMAT_JSON,
        ]
        if request.model is not None:
            # The per-stage model override the settings chain named (docs/09
            # `models.in_progress`): the spawn carries it only when set —
            # unset, the CLI's own default answers (KBN-89's recorded
            # precedence). The value comes from the chain or nowhere; a
            # literal model name here is what acceptance 3 refuses.
            cmd += ["--model", request.model]
        env = {**os.environ, **request.env, TOKEN_ENV: request.token}
        try:
            proc = subprocess.run(
                cmd, cwd=request.workdir, env=env, capture_output=True, text=True
            )
        except FileNotFoundError as exc:
            raise DriverError(
                f"{self._claude_bin} is not an executable the host can run: {exc}"
            ) from exc
        envelope = _parse_envelope(proc.stdout, cmd)
        usage = envelope.get("usage")
        cost = envelope.get("total_cost_usd")
        return DriverResult(
            exit_code=proc.returncode,
            usage=usage if isinstance(usage, dict) else None,
            cost_usd=cost if isinstance(cost, (int, float)) else None,
            transcript=proc.stdout,
        )


def select_driver(settings: WorkerSettings) -> SessionDriver:
    """The driver the host config selects (open point 3), or a refusal.

    `claude-code` is the only driver v1 ships; `custom:<path>` is deferred
    (docs/05: the shim lands when an analog is adopted) and any other name is
    unknown — each refuses loudly with what docs/05 names, never a guess.
    """

    name = settings.driver.name
    if name == CLAUDE_CODE:
        return ClaudeCodeDriver(settings.driver.claude_bin)
    if name.startswith(CUSTOM_DRIVER_PREFIX):
        raise DriverError(
            f"driver {name!r}: custom shims are deferred — v1 ships the "
            "direct claude-code path only (docs/05-session-driver)"
        )
    raise DriverError(
        f"driver {name!r} is not a driver this wrapper knows "
        f'(docs/05 names: "claude-code" | "custom:<path>")'
    )