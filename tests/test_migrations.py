"""M0's migration contract: ONE revision carrying the whole docs/03 DDL.

docs/03 is the schema authority and M0 forbids anything "added later", so the
expectations below are not hand-written column lists that could drift — they are
parsed out of the docs' own ```sql block and compared with what the repo's real
alembic env left in the SQLite file. A revision that dropped a column, or one that
grew a second file, fails here.

The mirror half used to live here as an assert over `docs/ru/03-data-model.md`,
which made a developer's suite red over a file that developer is forbidden to
edit. Comparing the two DDL blocks is the doc-drift checker's job now
(`kabanai.tools.doc_drift`, KBN-12), and it compares them with the same
extraction — which is why that extraction is imported from there instead of
living here.
"""

import asyncio
import importlib.util
from pathlib import Path

from alembic import command
from kabanai.core.db import readonly
from kabanai.tools.doc_drift import documented_columns, documented_indexes, sql_lines
from sqlalchemy import inspect as sa_inspect

REPO_ROOT = Path(__file__).resolve().parents[1]
REVISIONS = REPO_ROOT / "backend" / "kabanai" / "migrations" / "versions"
#: The docs carry the DDL once each; EN is the wording authority, and a mirror
#: that lags it is reported by the checker rather than asserted here.
SCHEMA_DOCS = REPO_ROOT / "docs" / "03-data-model.md"


def _first_drift(have: list[str], want: list[str]) -> int:
    """First line where two texts part ways (0 when their common prefix agrees).

    `strict=False` on the zip on purpose: a length difference is already in the
    assert's own numbers, and this only names where they first disagree.
    """

    return next(
        (
            number
            for number, (have, wanted) in enumerate(zip(have, want, strict=False), start=1)
            if have != wanted
        ),
        0,
    )


def revision_ddl() -> tuple[str, ...]:
    """The DDL tuple the one revision carries, read off the file itself.

    A revision file is not an importable name (`0001…` starts with a digit and
    `migrations/` is alembic's script dir, not a package), so it is executed
    under a name of our own — the same `DDL` tuple `upgrade` then executes.
    """

    spec = importlib.util.spec_from_file_location(
        "docs03_revision", REVISIONS / "0001_docs03_schema.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DDL


def _shape(conn) -> tuple[set[str], set[str]]:
    """Table and index names exactly as alembic left them in the SQLite file."""

    inspector = sa_inspect(conn)
    tables = set(inspector.get_table_names())
    indexes: set[str] = set()
    for name in tables:
        indexes |= {row["name"] for row in inspector.get_indexes(name)}
    return tables, indexes


def _columns(conn) -> dict[str, set[str]]:
    """Column names per table, read from the file rather than from the models."""

    inspector = sa_inspect(conn)
    return {
        name: {cell["name"] for cell in inspector.get_columns(name)}
        for name in inspector.get_table_names()
    }


async def read_board_shape() -> tuple[frozenset[str], frozenset[str]]:
    """Open the board file `KABANAI_DB` names and report its tables and indexes."""

    async with readonly() as conn:
        tables, indexes = await conn.run_sync(_shape)
    return frozenset(tables), frozenset(indexes)


async def read_board_columns() -> dict[str, set[str]]:
    """Columns of the board file `KABANAI_DB` names."""

    async with readonly() as conn:
        return await conn.run_sync(_columns)


def test_exactly_one_revision_exists() -> None:
    """M0 ships one Alembic revision; a second file means the DDL was split."""

    found = sorted(
        path.name for path in REVISIONS.glob("*.py") if not path.name.startswith("__")
    )
    assert found == ["0001_docs03_schema.py"], f"expected one revision, found {found}"


def test_the_revision_carries_the_documented_sql_text() -> None:
    """The revision is docs/03 verbatim: same statements, same order, same text.

    Line-by-line, not column-by-column: a paraphrased or reordered revision — or
    a docs edit the revision did not follow — fails here, which is what keeps the
    comments the two files carry from drifting apart silently.
    """

    documented = [line.rstrip() for line in sql_lines(SCHEMA_DOCS) if line.strip()]
    written = [
        line.rstrip()
        for clause in revision_ddl()
        for line in clause.splitlines()
        if line.strip()
    ]
    assert written == documented, (
        f"revision vs docs/03: {len(written)} lines against {len(documented)}; "
        f"first drift at line {_first_drift(written, documented)}"
    )


def test_upgrade_from_an_empty_file_lands_the_full_board(board_file, alembic_cfg) -> None:
    """`upgrade head` on an empty file is the fresh-clone path: full DDL, no gaps."""

    command.upgrade(alembic_cfg, "head")

    wanted_columns = documented_columns(sql_lines(SCHEMA_DOCS))
    tables, indexes = asyncio.run(read_board_shape())
    assert tables == set(wanted_columns) | {"alembic_version"}, (
        f"docs/03 names tables {sorted(wanted_columns)}, the board has {sorted(tables)}"
    )
    assert indexes == documented_indexes(sql_lines(SCHEMA_DOCS))
    columns = asyncio.run(read_board_columns())
    for table, wanted in wanted_columns.items():
        extra = columns.get(table, set()) - wanted
        missing = wanted - columns.get(table, set())
        assert not (extra or missing), (
            f"{table} on disk: +{sorted(extra)} -{sorted(missing)} vs docs/03"
        )


def test_downgrade_and_upgrade_round_trip(board_file, alembic_cfg) -> None:
    """The single revision is reversible: base empties it, head restores it."""

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")

    emptied, _ = asyncio.run(read_board_shape())
    assert "cards" not in emptied and "translation_jobs" not in emptied, (
        f"downgrade left {sorted(emptied)} behind"
    )

    command.upgrade(alembic_cfg, "head")
    restored, indexes = asyncio.run(read_board_shape())
    wanted = documented_columns(sql_lines(SCHEMA_DOCS))
    assert restored == set(wanted) | {"alembic_version"}
    assert indexes == documented_indexes(sql_lines(SCHEMA_DOCS))
    # `test_doc_drift.py` keeps the mirror half of this coverage: the same two
    # extractions, now reporting a DDL pair's difference instead of asserting it
    # away over a directory a coder may not edit.
