"""The board path is named, guarded, and never adopted from the CWD (docs/09).

docs/09-server-internals names the rule this file proves: the board file is
resolved once, explicit (`KABANAI_DB`, which the CLI's `--db` sets) or anchored
to the installation — the checkout the running package lives in — and never
against the process working directory. docs/06 names what a path that does not
name a board answers: `NOT_A_BOARD`, carrying the `path` tried, raised before
any board state is read — so the caller can never be handed an empty store
whose first lookup would answer `UNKNOWN_CARD` for a board nobody opened.

What the CWD-relative default cost, and what replaces it, in the order the
tests walk it:

* **the anchored default**: `db_path()` answers the same absolute path from any
  working directory — in-process across two chdirs, and in a fresh interpreter
  per directory, with a decoy `data/kabanai.sqlite` planted in each so a
  regression to CWD-relative resolution would surface the decoy instead of the
  installation's board;
* **the same verb from two working directories aims at the same board**: a real
  CLI walk (`card list` against a board the fixture already played) runs
  in-process from two cwds, each with a decoy planted, and answers identically
  with both decoys untouched;
* **a not-a-board file refuses with the named code**: bytes that are not a
  database, an empty file, and a valid SQLite file carrying no `alembic_version`
  table each answer `NOT_A_BOARD` with the path in `details`, and the file is
  left exactly as it was — nothing truncated, nothing written;
* **a read never creates**: a missing board path — parent directory and all —
  refuses on both a read and a write verb and leaves no file and no directory
  behind, because the openers no longer build what the migration owns;
* **the migration remains the only builder**: the same refused path, once
  brought to head by the repo's own alembic env, answers the same verb with the
  board — the guard refuses, it does not block;
* **the backup verb opens the board through the same guard**: a snapshot of a
  not-a-board path refuses `NOT_A_BOARD` (the CLI's backup branch renders the
  refusal now, not a traceback from `VACUUM INTO` against a file that never
  existed) and writes no destination, while a snapshot of a real board still
  lands a readable file.
"""

import io
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from alembic import command
from kabanai.cli import main
from kabanai.core.db import DEFAULT_DB_PATH, db_path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The bytes the "not a database" decoy is planted with: real file, wrong head.
#: Named because three tests plant it and the assertion below reads it back.
JUNK_BYTES = b"these bytes are not a database, whatever the name says\n"

#: Harness bound, not a board rule: how long the parent waits for a fresh
#: interpreter to import the package and print the resolved path. Measured on
#: this board it arrives in a fraction of a second; the bound only decides how
#: long a broken harness hangs.
SUBPROCESS_TIMEOUT_S = 60.0


def _run_cli(board: str, argv: list[str]) -> tuple[int, dict[str, object], str]:
    """The conftest CLI caller, bound to a path this test plants itself.

    Same shape as `conftest.cli` — streams redirected, `--db` passed — because
    most of this file aims the verb at files that are *not* boards, which the
    `board` fixture by definition never is.
    """

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", board, *argv])
    return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}, err.getvalue()


def _plant_not_a_board(tmp_path: Path, kind: str) -> Path:
    """One file per `NOT_A_BOARD` condition docs/06 names, at a board path."""

    path = tmp_path / f"{kind}.sqlite"
    if kind == "junk":
        path.write_bytes(JUNK_BYTES)
    elif kind == "empty":
        path.touch()
    elif kind == "unmigrated":
        # A valid SQLite file that the migration never stamped: SQLite opens it
        # fine, and the marker check is what refuses it.
        con = sqlite3.connect(path)
        try:
            con.execute("CREATE TABLE not_a_board(x)")
            con.commit()
        finally:
            con.close()
    else:
        raise AssertionError(f"unknown planted kind {kind!r}")
    return path


def test_the_anchored_default_answers_the_same_path_from_any_working_directory(
    tmp_path, monkeypatch
):
    """No `KABANAI_DB`: the default is the installation's board, from any cwd."""

    monkeypatch.delenv("KABANAI_DB", raising=False)
    seen = []
    for name in ("cwd-a", "cwd-b"):
        workdir = tmp_path / name
        workdir.mkdir()
        # The decoy a CWD-relative resolver would adopt: if the default were
        # resolved against the working directory, this path would surface.
        (workdir / "data").mkdir()
        (workdir / "data" / "kabanai.sqlite").write_bytes(JUNK_BYTES)
        monkeypatch.chdir(workdir)
        seen.append(db_path())

    assert seen[0] == seen[1]
    resolved = Path(seen[0])
    assert resolved.is_absolute()
    assert resolved == REPO_ROOT / "data" / "kabanai.sqlite"
    assert seen[0] == DEFAULT_DB_PATH


def test_a_fresh_interpreter_in_two_working_directories_resolves_the_same_board(
    tmp_path, monkeypatch
):
    """The same resolver, in processes of its own, from two cwds.

    The in-process test above could be fooled by harness state; a fresh
    interpreter imports `kabanai.core.db` cold and resolves the default from
    the package's own location — the installation — with a decoy planted in
    each working directory for a CWD-relative regression to trip over.
    """

    monkeypatch.delenv("KABANAI_DB", raising=False)
    env = {key: value for key, value in os.environ.items() if key != "KABANAI_DB"}
    env["PYTHONPATH"] = f"{REPO_ROOT}/backend"
    answers = []
    for name in ("cwd-a", "cwd-b"):
        workdir = tmp_path / name
        (workdir / "data").mkdir(parents=True)
        (workdir / "data" / "kabanai.sqlite").write_bytes(JUNK_BYTES)
        run = subprocess.run(
            [
                sys.executable,
                "-c",
                "from kabanai.core.db import db_path; print(db_path())",
            ],
            env=env,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_S,
        )
        assert run.returncode == 0, f"resolver failed in {workdir}: {run.stderr}"
        answers.append(run.stdout.strip())

    assert answers[0] == answers[1]
    assert Path(answers[0]).is_absolute()
    assert Path(answers[0]) == REPO_ROOT / "data" / "kabanai.sqlite"


def test_the_same_verb_from_two_working_directories_aims_at_the_same_board(
    played, tmp_path, monkeypatch
):
    """A real CLI walk, run from two cwds with a decoy planted in each.

    `card list` against the played board must answer the same rows from both
    working directories. If any layer of the pipeline consulted the CWD for
    the board, the decoy would be opened instead and the call would refuse
    `NOT_A_BOARD` on the decoy's bytes — so identical answers with both decoys
    untouched are the proof, not an assertion that a guard exists.
    """

    board = str(played["board"])
    bodies = []
    for name in ("cwd-a", "cwd-b"):
        workdir = tmp_path / name
        (workdir / "data").mkdir(parents=True)
        decoy = workdir / "data" / "kabanai.sqlite"
        decoy.write_bytes(JUNK_BYTES)
        monkeypatch.chdir(workdir)
        code, body, err = _run_cli(board, ["card", "list", "--project", "kaban"])
        assert code == 0, f"`card list` from {workdir} refused: {err}"
        assert decoy.read_bytes() == JUNK_BYTES, f"the decoy in {workdir} was touched"
        bodies.append(body)

    assert isinstance(bodies[0], list) and bodies[0], "the played board holds a card"
    assert bodies[0] == bodies[1], "the same verb answered differently per cwd"


@pytest.mark.parametrize("kind", ("junk", "empty", "unmigrated"))
def test_a_not_a_board_file_refuses_with_the_code_and_the_path(tmp_path, kind, monkeypatch):
    """docs/06's three conditions, one code, the path tried in `details`.

    Each planted file is read back afterwards: the refusal read nothing,
    wrote nothing, and left the file exactly as it was planted.
    """

    path = _plant_not_a_board(tmp_path, kind)
    monkeypatch.setenv("KABANAI_DB", str(path))
    before = path.read_bytes()

    code, _body, err = _run_cli(str(path), ["card", "list", "--project", "kaban"])

    refusal = json.loads(err)["error"]
    assert code == 1
    assert refusal["code"] == "NOT_A_BOARD"
    assert refusal["details"]["path"] == str(path)
    assert path.read_bytes() == before, f"the {kind} file was rewritten by a refusal"


def test_a_read_against_a_missing_board_file_creates_no_file_and_no_directory(
    tmp_path, monkeypatch
):
    """A read never creates the board, and never creates where it would live."""

    missing = tmp_path / "no-such-dir" / "board.sqlite"
    monkeypatch.setenv("KABANAI_DB", str(missing))

    code, _body, err = _run_cli(str(missing), ["card", "list", "--project", "kaban"])

    refusal = json.loads(err)["error"]
    assert code == 1
    assert refusal["code"] == "NOT_A_BOARD"
    assert refusal["details"]["path"] == str(missing)
    assert not missing.exists(), "the read created the board file"
    assert not missing.parent.exists(), "the read created the board's parent directory"


def test_a_write_against_a_missing_board_file_creates_no_file_and_no_directory(
    tmp_path, monkeypatch
):
    """The write door is guarded the same way: no empty store, no directory.

    A write against a path that names no board used to build the parent, let
    SQLite create the file, and then fail on a missing table. It refuses with
    the named code now, having created nothing.
    """

    missing = tmp_path / "no-such-dir" / "board.sqlite"
    monkeypatch.setenv("KABANAI_DB", str(missing))

    code, _body, err = _run_cli(
        str(missing),
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
    )

    refusal = json.loads(err)["error"]
    assert code == 1
    assert refusal["code"] == "NOT_A_BOARD"
    assert refusal["details"]["path"] == str(missing)
    assert not missing.exists(), "the refused write created the board file"
    assert not missing.parent.exists(), "the refused write created the parent directory"


def test_the_migration_builds_the_board_the_verb_refused(tmp_path, monkeypatch, alembic_cfg):
    """The guard refuses; it does not block. Only the migration builds a board.

    The same path the read verb refused — parent directory and all — is taken
    to head by the repo's own alembic env, and the same verb then answers the
    board: the refusal names the gap (build it, or point elsewhere), and the
    caller's move works.
    """

    db = tmp_path / "deep" / "board.sqlite"
    monkeypatch.setenv("KABANAI_DB", str(db))

    code, _body, err = _run_cli(str(db), ["card", "list", "--project", "kaban"])
    assert code == 1
    assert json.loads(err)["error"]["code"] == "NOT_A_BOARD"
    assert not db.parent.exists()

    command.upgrade(alembic_cfg, "head")
    assert db.is_file(), "the migration did not build the board it was pointed at"

    code, _body, err = _run_cli(
        str(db),
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
    )
    assert code == 0, f"the built board refused the verb: {err}"


def test_backup_of_a_not_a_board_refuses_and_writes_no_destination(tmp_path, monkeypatch):
    """The backup branch renders the refusal now, not a `VACUUM INTO` traceback.

    Before the guard, a snapshot of a missing or junk path compacted *nothing*
    into the destination and left a board file that never existed. The refusal
    names the code, the destination is not created, and the source is untouched.
    """

    junk = _plant_not_a_board(tmp_path, "junk")
    dest = tmp_path / "snapshot.sqlite"
    monkeypatch.setenv("KABANAI_DB", str(junk))

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", str(junk), "backup", str(dest)])

    assert code == 1
    assert json.loads(err.getvalue())["error"]["code"] == "NOT_A_BOARD"
    assert not dest.exists(), "the refused backup wrote its destination"
    assert junk.read_bytes() == JUNK_BYTES


def test_backup_of_a_real_board_still_lands_a_readable_snapshot(board, tmp_path, monkeypatch):
    """The guard passes the board through: a snapshot of a real board is a board."""

    dest = tmp_path / "snapshot.sqlite"
    monkeypatch.setenv("KABANAI_DB", board)

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", board, "backup", str(dest)])

    assert code == 0, err.getvalue()
    con = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        con.close()
    assert "alembic_version" in tables
    assert "cards" in tables