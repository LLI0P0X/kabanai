"""Fixtures every test shares: a real board file in a temp directory, at head.

One `KABANAI_DB` variable picks the board for the CLI, the server, the migrations
and the tests (docs/09-server-internals), so the only setup a board test needs is
a temp SQLite file brought to alembic head by the repo's own migration env.

What each test then asks for by name: `board` (a board at head, empty), `board_file`
(an empty file a migration test will drive itself), `alembic_cfg` (a handle on the
repo's alembic env), `call` (a CLI caller bound to this test's board) and `played`
(a board the CLI already walked, plus a token per project — docs/06's read surface
and docs/09's SSE stream both need content and a token to authenticate with).
"""

import io
import json
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from kabanai.cli import main

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO_ROOT / "backend" / "kabanai" / "migrations"


def alembic_config() -> Config:
    """The repo's own alembic env, addressed absolutely, for the Config API."""

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return cfg


def cli(board: str, argv: list[str]) -> tuple[int, dict[str, object], str]:
    """Run a CLI verb in-process; hand back (exit code, stdout JSON, stderr).

    The streams are redirected rather than read through pytest's `capsys`: a test
    that makes several calls would otherwise see every earlier call's JSON again and
    fail on `Extra data`, and the CLI writes refusals to stderr, not stdout.
    """

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", board, *argv])
    return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}, err.getvalue()


@pytest.fixture
def board_file(tmp_path, monkeypatch) -> Path:
    """A fresh, empty board file picked by `KABANAI_DB`."""

    db = tmp_path / "board.sqlite"
    monkeypatch.setenv("KABANAI_DB", str(db))
    return db


@pytest.fixture
def board(board_file) -> str:
    """The empty file, taken to head by the real migration (alembic `upgrade head`)."""

    command.upgrade(alembic_config(), "head")
    return str(board_file)


@pytest.fixture
def alembic_cfg() -> Config:
    """A test's own handle on the repo's alembic env, for its own upgrade/downgrade.

    Alembic's `env.py` calls `asyncio.run`, so migration commands belong in a
    *synchronous* test; the board itself is read back with `asyncio.run` around an
    async helper (see `tests/test_migrations.py`).
    """

    return alembic_config()


@pytest.fixture
def call(board) -> Callable[[list[str]], tuple[int, dict[str, object], str]]:
    """This test's board, with a one-argument CLI caller bound to it."""

    return lambda argv: cli(board, argv)


#: Injected like the caller above: a fixture hands a function to a test, which is
#: how conftest shares helpers without an import a test could not write.
@pytest.fixture
def refusal_code() -> Callable[[str], str]:
    """The code inside a CLI refusal body, or "" when the call answered normally."""

    def extract(err: str) -> str:
        return str(json.loads(err).get("error", {}).get("code", "")) if err.strip() else ""

    return extract


@pytest.fixture
def played(board) -> dict[str, object]:
    """A board the CLI already drove: two projects, two humans, one card, tokens.

    The REST and SSE tests need a board with content and a token each project
    accepts; the board-walk test builds its own walk and asserts on it.
    """

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"],
        ["project", "add", "kild", "--prefix", "KLD", "--owner", "pavel"],
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "a card for the transport tests",
        ],
        [
            "card",
            "add",
            "--project",
            "kild",
            "--actor",
            "pavel",
            "--title",
            "a card in the other project",
        ],
    ):
        code, _result, err = cli(board, argv)
        assert code == 0, f"CLI refused the fixture walk: {err}"
    tokens: dict[str, str] = {}
    for project, human in (("kaban", "llipox"), ("kild", "pavel")):
        code, body, err = cli(
            board,
            ["token", "issue", "--project", project, "--actor", human],
        )
        assert code == 0, f"CLI refused to mint a token: {err}"
        tokens[project] = str(body["token"])
    return {"board": board, "tokens": tokens}
