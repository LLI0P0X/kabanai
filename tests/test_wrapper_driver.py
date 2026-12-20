"""KBN-78: the wrapper's driver spawn and skills sync (docs/05 duties 2-3).

The same shape `tests/test_wrapper_git.py` and `tests/test_wrapper_close.py`
walk — **real** temporary git repositories (a local bare origin: real git, no
network, no credential), a **real** board reached through the board's own MCP
door in-process, and the fixtures reused from those files — with the one
stand-in this card's proof shape needs (KBN-78 open point 6): the `claude` CLI
may not exist in the test environment and there is no network, so the driver's
real spawn path — the real subprocess leg, the real command line, the real env
— runs a stand-in CLI script the host config names (`driver.claude_bin`). The
stand-in records what it was run with and answers the result envelope
docs/05's outputs name; only the CLI binary stands in. Everything else the
tests walk is real: the worktree the git duty creates, the skills rows in the
test board's real `skills` table, the board's verbs for everything the duties
write.

The four acceptance items, each proven here:

* **driver-interface** — the wrapper spawns a session through a driver
  interface with the inputs and outputs docs/05 names (prompt, workdir, MCP
  config, env with the scoped token, budgets, permission profile in; result
  JSON with usage and cost, transcript, exit status out), and `claude-code`
  is its implementation;
* **skills-synced-by-sha** — the project's skills rows (shared and its own)
  are written to the worktree's `.claude/skills/` and compared by `sha`, so
  an unchanged skill is not rewritten;
* **the-server-holds-no-session** — no driver, skills read or session spawn
  enters `backend/`: `tests/test_no_git.py` still reads every shipped server
  module and passes (the acceptance's own verify command runs it; this card's
  diff touches no file under `backend/`);
* **the-demo-shape-is-the-contract** — the driver's inputs match what
  `demo/session.sh` ran by hand: prompt, workdir, MCP config, scoped token,
  permission profile.

Plus the readings the card records as open points: the skills read path is a
`BoardClient` verb — its server-side read landed with the skills library
(KBN-87: docs/06's `get_skills` row, `skills.service.read`), and what stays
owed is the wrapper's production MCP-client path (open point 1's other half:
the rows are seeded as test scaffolding on the test board, read back by a
double answering with the SQL the production read runs), the driver selection
reads the host config (open point 3), the budgets input is carried not
enforced (open point 4), the v1 output leg is end-only JSON (open point 5),
the sha comparison is the row's column against the file's hash (open point
7), and the emitted MCP config and the env token (open point 8).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from kabanai_worker.config import BoardSettings, DriverSettings, GitSettings, WorkerSettings
from kabanai_worker.driver import (
    TOKEN_ENV,
    ClaudeCodeDriver,
    DriverError,
    DriverResult,
    PermissionProfile,
    SpawnRequest,
    select_driver,
    to_session_result,
)
from kabanai_worker.git import GitDuty, PrepareResult
from kabanai_worker.skills import SkillsError, SyncResult, sync_project_skills
from test_wrapper_git import PROJECT, CliCall, DoorBoard, _card, _make_origin

AGENT = "wrapper-dev"
#: A synthetic attempt id; its first six characters name the worktree directory
#: (the git duty's rule, docs/07 execution layout).
ATTEMPT_ID = "01KBN78WRAPPER000000000001"
#: The board door the host declares for the session's MCP config (open point 8:
#: a host-side mirror — the wrapper never reads the server's config).
DOOR = "http://board.test/mcp"
#: The initial prompt's shape: the card payload (04) with the card id pinned
#: (docs/05 duty 3). The demo's prompt was prose; the shape is what the
#: acceptance pins.
PROMPT = "the card payload as the initial prompt, with the card id pinned"
#: The allowed tools `demo/session.sh` ran with, as one space-joined string —
#: the demo's shape (every other tool refused rather than prompted for,
#: because `-p` has no one to answer a prompt).
DEMO_ALLOWED_TOOLS = (
    "mcp__kabanai__*",
    "Bash(git *)",
    "Bash(ls *)",
    "Bash(cat *)",
    "Bash(test *)",
    "Bash(grep *)",
    "Bash(wc *)",
    "Read",
    "Write",
    "Edit",
)

#: The stand-in CLI (open point 6's proof shape): records the command line, the
#: cwd, the `KABANAI_*` env and the emitted MCP config it was handed, then
#: answers the result envelope docs/05's outputs name. `STANDIN_OUTPUT=text`
#: answers prose instead (the contract-violation leg); `STANDIN_EXIT` sets the
#: exit status (the session-failed leg).
_STANDIN_SOURCE = """\
import json
import os
import sys

args = sys.argv[1:]
record = {"argv": args, "cwd": os.getcwd()}
record["env"] = {k: v for k, v in os.environ.items() if k.startswith("KABANAI_")}
if "--mcp-config" in args:
    path = args[args.index("--mcp-config") + 1]
    with open(path, "rb") as handle:
        record["mcp_config"] = handle.read().decode("utf-8")
    record["mcp_config_mode"] = oct(os.stat(path).st_mode & 0o777)
with open(os.environ["STANDIN_RECORD"], "w", encoding="utf-8") as handle:
    json.dump(record, handle)
if os.environ.get("STANDIN_OUTPUT") == "text":
    print("prose, not the contract")
    sys.exit(0)
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "the session's answer",
    "total_cost_usd": 0.42,
    "usage": {"input_tokens": 1200, "output_tokens": 340},
}))
sys.exit(int(os.environ.get("STANDIN_EXIT", "0")))
"""


# --------------------------------------------------------------------------
# The board side: DoorBoard plus the skills read the protocol names
# --------------------------------------------------------------------------


class SkillsBoard(DoorBoard):
    """DoorBoard plus the `get_skills` verb (KBN-78 open point 1).

    The server-side read the verb names landed with the skills library
    (KBN-87: docs/06's `get_skills` row, `skills.service.read`). The
    production MCP client is still owed, so this double answers the verb with
    the SQL the production read runs: shared (`project_id` NULL) and the
    project's own rows, from the test board's real `skills` table. The rows
    are seeded as test scaffolding (the test builds its own board —
    CLAUDE.md); tests/test_skills.py walks the real door's body into the same
    duty.
    """

    def __init__(self, token: str, board_file: Path) -> None:
        super().__init__(token)
        self._board_file = board_file

    async def get_skills(self, project: str) -> dict[str, Any]:
        con = sqlite3.connect(f"file:{self._board_file}?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT name, version, content, sha, project_id FROM skills "
                "WHERE project_id IS NULL "
                "OR project_id = (SELECT id FROM projects WHERE name = ?)",
                (project,),
            ).fetchall()
        finally:
            con.close()
        return {"skills": [dict(row) for row in rows]}


# --------------------------------------------------------------------------
# The test's world
# --------------------------------------------------------------------------


@dataclass
class Env:
    """One test's world: the board walk, a real git origin, the wrapper, the
    host's transcript root, the stand-in CLI and where it records."""

    call: CliCall
    board: SkillsBoard
    duty: GitDuty
    origin: Path
    cache_dir: Path
    runs_dir: Path
    board_file: Path
    settings: WorkerSettings
    standin: Path
    record: Path


@pytest.fixture
def env(played: dict[str, object], call: CliCall, tmp_path: Path) -> Env:
    """The kaban project (from `played`), the agent the wrapper acts as, a real
    origin, the host config the driver duty reads, and the duties wired to the
    in-process door plus the stand-in CLI.
    """

    code, _body, err = call(["agent", "add", AGENT, "--project", PROJECT, "--level", "2"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", AGENT])
    assert code == 0, f"the board refused to mint a token: {err}"
    token = str(body["token"])
    origin = _make_origin(tmp_path)
    cache_dir = tmp_path / "cache"
    runs_dir = tmp_path / "runs"
    standin = tmp_path / "claude-standin"
    standin.write_text(f"#!{sys.executable}\n" + _STANDIN_SOURCE, encoding="utf-8")
    standin.chmod(0o755)
    settings = WorkerSettings(
        git=GitSettings(repo_cache_dir=str(cache_dir), git_hosts={PROJECT: str(origin)}),
        runs_dir=str(runs_dir),
        board=BoardSettings(mcp_url=DOOR, token=token),
        driver=DriverSettings(name="claude-code", claude_bin=str(standin)),
    )
    board = SkillsBoard(token, Path(str(played["board"])))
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
        standin=standin,
        record=tmp_path / "standin-record.json",
    )


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _config_path(workdir: Path) -> Path:
    """The emitted config's home: a sibling of the worktree (open point 8)."""

    return workdir.parent / f"{workdir.name}.mcp.json"


def _spawn(env: Env, workdir: Path, extra_env: dict[str, str] | None = None) -> DriverResult:
    """One spawn through the driver the host config selects, in `workdir`."""

    driver = select_driver(env.settings)
    request = SpawnRequest(
        prompt=PROMPT,
        workdir=workdir,
        mcp_url=env.settings.board.mcp_url,
        token=env.settings.board.token,
        permission_profile=PermissionProfile(
            allowed_tools=DEMO_ALLOWED_TOOLS, permission_mode="acceptEdits"
        ),
        env={"STANDIN_RECORD": str(env.record), **(extra_env or {})},
    )
    return driver.spawn(request)


def _record(env: Env) -> dict[str, Any]:
    """What the stand-in recorded when it was run."""

    return json.loads(env.record.read_text(encoding="utf-8"))


def _seed_skill(
    board_file: Path, project: str | None, name: str, content: str, sha: str | None = None
) -> str:
    """One row in the test board's real `skills` table — test scaffolding.

    The skills module writes this table through the create/update doors
    (KBN-87), but the rows a sync walks are still seeded directly: these
    tests walk the duty through doubles over scaffolding rows, and the
    wrapper's production MCP-client path is owed (open point 1). The live
    board holds zero rows. The sha defaults to the sha256 of the content —
    the reading the wrapper's comparison carries (open point 7); a test may
    seed a sha that is not the content's hash (the failsafe leg).
    """

    sha = sha if sha is not None else hashlib.sha256(content.encode("utf-8")).hexdigest()
    project_id: str | None = None
    if project is not None:
        con = sqlite3.connect(board_file)
        try:
            row = con.execute("SELECT id FROM projects WHERE name = ?", (project,)).fetchone()
        finally:
            con.close()
        assert row is not None, f"the played board has no project {project!r}"
        project_id = str(row[0])
    con = sqlite3.connect(board_file)
    try:
        con.execute(
            "INSERT INTO skills (id, project_id, name, version, content, sha) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (f"skill-{uuid.uuid4()}", project_id, name, 1, content, sha),
        )
        con.commit()
    finally:
        con.close()
    return sha


def _update_shared_skill(board_file: Path, name: str, content: str) -> str:
    """Change a shared row's content; hand back the sha the change lands as."""

    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    con = sqlite3.connect(board_file)
    try:
        con.execute(
            "UPDATE skills SET content = ?, sha = ? WHERE name = ? AND project_id IS NULL",
            (content, sha, name),
        )
        con.commit()
    finally:
        con.close()
    return sha


# --------------------------------------------------------------------------
# Acceptance 1 + 4: the driver interface, and the demo's shape as the contract
# --------------------------------------------------------------------------


def test_the_driver_runs_the_command_line_the_demo_walked(env: Env) -> None:
    """The driver's command line is what `demo/session.sh` ran by hand: the
    prompt as `-p`'s value, the MCP config passed on the command line, the
    allowed tools joined as the demo joined them, the permission mode — and
    docs/05's output form (open point 5: the end-only result JSON; the demo
    ran text, but the demo is a record and docs are the spec).
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[PrepareResult, dict[str, Any], DriverResult]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        result = _spawn(env, prepared.worktree)
        return prepared, _record(env), result

    prepared, record, result = asyncio.run(walk())

    argv = record["argv"]
    assert argv[0] == "-p", argv
    assert argv[1] == PROMPT, argv
    assert argv[argv.index("--mcp-config") + 1] == str(_config_path(prepared.worktree)), argv
    assert argv[argv.index("--allowedTools") + 1] == " ".join(DEMO_ALLOWED_TOOLS), argv
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits", argv
    assert argv[argv.index("--output-format") + 1] == "json", argv
    # The session runs in the worktree the git duty created (docs/05 duty 3).
    assert Path(record["cwd"]).resolve() == prepared.worktree.resolve(), record["cwd"]
    assert result.exit_code == 0


def test_the_driver_emits_the_mcp_config_and_the_env_token(env: Env) -> None:
    """Open point 8: the emitted config is the demo's walked shape — an
    `.mcp.json`-shaped file at mode 600 carrying the door URL and the bearer
    header — a sibling of the worktree and never inside it (duty 4's
    changed-files read must not see it), and docs/05 duty 3's scoped token
    also rides the session env under `KABANAI_TOKEN`.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[PrepareResult, dict[str, Any]]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        _spawn(env, prepared.worktree)
        return prepared, _record(env)

    prepared, record = asyncio.run(walk())

    config_path = _config_path(prepared.worktree)
    assert config_path.is_file(), "the driver emitted no MCP config"
    assert oct(config_path.stat().st_mode & 0o777) == "0o600", "the config is not mode 600"
    emitted = json.loads(record["mcp_config"])
    assert emitted == {
        "mcpServers": {
            "kabanai": {
                "type": "http",
                "url": DOOR,
                "headers": {"Authorization": f"Bearer {env.settings.board.token}"},
            }
        }
    }, emitted
    # The file the session saw is the file the host holds afterwards.
    assert emitted == json.loads(config_path.read_text(encoding="utf-8"))
    # docs/05 duty 3: "scoped token in env".
    assert record["env"][TOKEN_ENV] == env.settings.board.token, record["env"]


def test_the_result_carries_the_usage_cost_and_transcript(env: Env) -> None:
    """docs/05's outputs: the result JSON's usage and cost, the raw session
    output as the transcript duty 5 saves, the exit status — and the mapping
    to the close's input contract (KBN-77): the cost folds into the usage
    dict, the shape the close's tests already carry it in.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> DriverResult:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        return _spawn(env, prepared.worktree)

    result = asyncio.run(walk())

    assert result.exit_code == 0
    assert result.usage == {"input_tokens": 1200, "output_tokens": 340}, result.usage
    assert result.cost_usd == 0.42, result.cost_usd
    assert json.loads(result.transcript)["type"] == "result", result.transcript

    mapped = to_session_result(result)
    assert mapped.exit_code == 0
    assert mapped.usage == {"input_tokens": 1200, "output_tokens": 340, "cost_usd": 0.42}
    assert mapped.transcript == result.transcript
    assert mapped.timed_out is False


def test_a_session_that_exits_nonzero_reports_its_exit_code(env: Env) -> None:
    """A session that ran and failed is not a driver failure: the exit code
    rides the result (the guaranteed close files it, docs/05 duty 4), and the
    envelope's usage and cost still parse. No false success, no swallowed
    failure.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> DriverResult:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        return _spawn(env, prepared.worktree, {"STANDIN_EXIT": "3"})

    result = asyncio.run(walk())
    assert result.exit_code == 3, result
    assert result.usage == {"input_tokens": 1200, "output_tokens": 340}, result.usage


def test_a_cli_the_host_cannot_run_is_a_driver_error(tmp_path: Path) -> None:
    """The driver failure surface (docs/05 duty 1's shape, carried by
    `DriverError`): a CLI the host cannot run raises with the command named —
    never a silent fallback.
    """

    workdir = tmp_path / "plain"
    workdir.mkdir()
    settings = WorkerSettings(
        board=BoardSettings(mcp_url=DOOR, token="t"),
        driver=DriverSettings(claude_bin=str(tmp_path / "nowhere")),
    )
    driver = select_driver(settings)
    request = SpawnRequest(
        prompt=PROMPT,
        workdir=workdir,
        mcp_url=DOOR,
        token="t",
        permission_profile=PermissionProfile(
            allowed_tools=DEMO_ALLOWED_TOOLS, permission_mode="acceptEdits"
        ),
    )
    with pytest.raises(DriverError, match="not an executable"):
        driver.spawn(request)


def test_output_that_is_not_the_contract_is_a_driver_error(tmp_path: Path) -> None:
    """The CLI that did not answer the result JSON is a driver failure
    surfaced the way `GitError` surfaces a failed git command: the command and
    the output travel with it.
    """

    workdir = tmp_path / "plain"
    workdir.mkdir()
    standin = tmp_path / "chatty"
    standin.write_text(f"#!{sys.executable}\nprint('prose, not the contract')\n", encoding="utf-8")
    standin.chmod(0o755)
    settings = WorkerSettings(
        board=BoardSettings(mcp_url=DOOR, token="t"),
        driver=DriverSettings(claude_bin=str(standin)),
    )
    driver = select_driver(settings)
    request = SpawnRequest(
        prompt=PROMPT,
        workdir=workdir,
        mcp_url=DOOR,
        token="t",
        permission_profile=PermissionProfile(
            allowed_tools=DEMO_ALLOWED_TOOLS, permission_mode="acceptEdits"
        ),
    )
    with pytest.raises(DriverError, match="did not answer the result JSON"):
        driver.spawn(request)


def test_a_spawn_that_names_no_door_or_token_is_refused(tmp_path: Path) -> None:
    """A refusal is part of the contract (CLAUDE.md): a spawn that names no
    board door or no scoped token raises — an MCP config pointing nowhere is
    the silent fallback the contract forbids.
    """

    workdir = tmp_path / "plain"
    workdir.mkdir()
    driver = ClaudeCodeDriver()
    profile = PermissionProfile(allowed_tools=DEMO_ALLOWED_TOOLS, permission_mode="acceptEdits")
    with pytest.raises(DriverError, match="no board door"):
        driver.spawn(
            SpawnRequest(
                prompt=PROMPT, workdir=workdir, mcp_url="", token="t", permission_profile=profile
            )
        )
    with pytest.raises(DriverError, match="no scoped token"):
        driver.spawn(
            SpawnRequest(
                prompt=PROMPT, workdir=workdir, mcp_url=DOOR, token="", permission_profile=profile
            )
        )


def test_the_driver_selection_reads_the_host_config() -> None:
    """Open point 3: the wrapper reads the selected driver from its host
    config mirror — the per-runner TOML key's host-side copy (the control
    plane that snapshots it into `agents.driver` is out of this card's scope,
    and no read answers the driver). v1 ships `claude-code`; `custom:<path>`
    is deferred (docs/05) and an unknown name is refused by name.
    """

    assert isinstance(select_driver(WorkerSettings()), ClaudeCodeDriver)
    with pytest.raises(DriverError, match="deferred"):
        select_driver(WorkerSettings(driver=DriverSettings(name="custom:/opt/claude-shim")))
    with pytest.raises(DriverError, match="not a driver this wrapper knows"):
        select_driver(WorkerSettings(driver=DriverSettings(name="gpt-code")))


# --------------------------------------------------------------------------
# Acceptance 2: skills synced by sha, into the worktree the git card creates
# --------------------------------------------------------------------------


def test_the_projects_skills_are_written_to_the_worktree(env: Env) -> None:
    """The project's rows — shared and its own — land in
    `.claude/skills/<name>/SKILL.md` in the worktree the git duty creates,
    pulled through the board's verb.
    """

    _seed_skill(env.board_file, None, "lint", "the shared skill body\n")
    _seed_skill(env.board_file, PROJECT, "review-gate", "the project's own skill body\n")

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[PrepareResult, SyncResult]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        return prepared, await sync_project_skills(env.board, PROJECT, prepared.worktree)

    prepared, sync = asyncio.run(walk())

    # Shared first, the project's own last (the ordering the collision rule
    # rests on); both written.
    assert sync.written == ["lint", "review-gate"], sync
    assert sync.skipped == [], sync
    lint = prepared.worktree / ".claude" / "skills" / "lint" / "SKILL.md"
    assert lint.read_text(encoding="utf-8") == "the shared skill body\n"
    gate = prepared.worktree / ".claude" / "skills" / "review-gate" / "SKILL.md"
    assert gate.read_text(encoding="utf-8") == "the project's own skill body\n"


def test_an_unchanged_skill_is_not_rewritten(env: Env) -> None:
    """The acceptance's proof shape: sync twice — the second sync skips the
    unchanged skill by name (`SyncResult.skipped`), and the file's stamp
    stands still (a rewrite would move it).
    """

    _seed_skill(env.board_file, None, "lint", "the shared skill body\n")

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[PrepareResult, SyncResult, SyncResult, int]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        first = await sync_project_skills(env.board, PROJECT, prepared.worktree)
        path = prepared.worktree / ".claude" / "skills" / "lint" / "SKILL.md"
        stamped = path.stat().st_mtime_ns
        second = await sync_project_skills(env.board, PROJECT, prepared.worktree)
        return prepared, first, second, stamped

    prepared, first, second, stamped = asyncio.run(walk())

    assert first.written == ["lint"], first
    assert second.skipped == ["lint"], second
    assert second.written == [], second
    path = prepared.worktree / ".claude" / "skills" / "lint" / "SKILL.md"
    assert path.stat().st_mtime_ns == stamped, "the unchanged skill was rewritten"


def test_a_changed_skill_is_rewritten(env: Env) -> None:
    """A row whose content changed between two syncs carries a new sha: the
    file's hash no longer matches, so the second sync rewrites it from the new
    content (the first sync wrote the old content and is skipped by neither —
    it wrote).
    """

    _seed_skill(env.board_file, None, "lint", "the shared skill body\n")

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[PrepareResult, SyncResult, SyncResult, str]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        first = await sync_project_skills(env.board, PROJECT, prepared.worktree)
        new_sha = _update_shared_skill(env.board_file, "lint", "the changed skill body\n")
        second = await sync_project_skills(env.board, PROJECT, prepared.worktree)
        return prepared, first, second, new_sha

    prepared, first, second, new_sha = asyncio.run(walk())

    assert first.written == ["lint"], first
    assert second.written == ["lint"], second
    assert second.skipped == [], second
    path = prepared.worktree / ".claude" / "skills" / "lint" / "SKILL.md"
    assert path.read_text(encoding="utf-8") == "the changed skill body\n"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == new_sha


def test_a_shared_project_name_collision_lets_the_project_own_win(env: Env) -> None:
    """`UNIQUE (project_id, name)` allows a shared skill and the project's own
    to carry one name (a NULL project id does not collide with itself); the
    project's own wins — it is written last (open point 7's recorded reading).
    """

    _seed_skill(env.board_file, None, "lint", "the shared body\n")
    _seed_skill(env.board_file, PROJECT, "lint", "the project's own body\n")

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> PrepareResult:
        return await env.duty.prepare(key, ATTEMPT_ID)

    prepared = asyncio.run(walk())
    asyncio.run(sync_project_skills(env.board, PROJECT, prepared.worktree))

    path = prepared.worktree / ".claude" / "skills" / "lint" / "SKILL.md"
    assert path.read_text(encoding="utf-8") == "the project's own body\n"


def test_a_skill_name_that_is_not_a_safe_segment_is_refused(env: Env) -> None:
    """A name that is not a single safe path segment is refused `SkillsError`
    — never silently sanitized — and the refusal lands before any write: a
    malformed row aborts the whole sync, never a partial one.
    """

    _seed_skill(env.board_file, None, "a/b", "the escaped body\n")

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[PrepareResult, SkillsError | None]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        error: SkillsError | None = None
        try:
            await sync_project_skills(env.board, PROJECT, prepared.worktree)
        except SkillsError as exc:
            error = exc
        return prepared, error

    prepared, error = asyncio.run(walk())

    assert error is not None, "a name escaping the skills directory was not refused"
    assert not (prepared.worktree / ".claude").exists(), "a partial write landed"


def test_a_row_whose_sha_does_not_match_its_content_is_never_wrongly_skipped(
    env: Env,
) -> None:
    """The failsafe open point 7's reading carries: a row whose sha is not the
    content's hash never matches the file's hash, so the file is rewritten
    every sync — a wrong skip is impossible.
    """

    _seed_skill(env.board_file, None, "lint", "the shared skill body\n", sha="deadbeef")

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[SyncResult, SyncResult]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        first = await sync_project_skills(env.board, PROJECT, prepared.worktree)
        return first, await sync_project_skills(env.board, PROJECT, prepared.worktree)

    first, second = asyncio.run(walk())
    assert first.written == ["lint"] and first.skipped == [], first
    assert second.written == ["lint"] and second.skipped == [], second