"""The doc-drift checker, exercised on a tree this file wrote.

Note B (KBN-12) sets the shape of this suite: no test here runs the checker over
*this repository's* `docs/`, because that would make every future English doc
edit turn a developer's suite red over a mirror that developer is forbidden to
touch — the exact failure `coder-gates-stay-green` names. Everything below builds
its own ledger and its own English files under `tmp_path`, and no test here
touches a database of any kind, live or temp.
"""

from __future__ import annotations

import ast
import hashlib
import shlex
from pathlib import Path

import pytest
from kabanai.core.config import DocDrift
from kabanai.tools import doc_drift
from kabanai.tools.doc_drift import CheckerError, Report, check

MANIFEST = "docs/ru/TRANSLATION.md"
DATE = "2026-01-01"

ENGLISH = "# Overview\n\nWhat the board is.\n"
DRIFTED = "# Overview\n\nWhat the board is, edited after the translation.\n"
RECORD = "# A dated record\n\nObserved on M0.\n"
UNROWED = "# A doc nobody added a row for\n\nOops.\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def mirrored_row(relative: str, text: str, date: str = DATE) -> str:
    return f"| `{relative}` | `{sha(text)}` | {date} |"


def exception_row(relative: str, why: str) -> str:
    return f"| `{relative}` | {why} |"


def ledger_text(mirrored: list[str], exceptions: list[str], russian: str = "") -> str:
    """The two tables the real ledger carries, plus its Russian prose half."""

    return "\n".join(
        [
            "# Translation ledger",
            "",
            "| English original | SHA-256 at translation time | Translated on |",
            "| --- | --- | --- |",
            *mirrored,
            "",
            "## Not mirrored, on purpose",
            "",
            "| English original | Why there is no Russian row |",
            "| --- | --- |",
            *exceptions,
            "",
            "---",
            "",
            russian or "Половина на русском: проза, таблиц здесь нет.",
            "",
        ]
    )


def build(
    tmp_path: Path,
    *,
    manifest: str = MANIFEST,
    mirrored: list[str] | None = None,
    exceptions: list[str] | None = None,
    russian: str = "",
) -> Path:
    """A miniature repository: two mirrored docs, one excused, one with no row."""

    english = {"README.md": ENGLISH, "docs/01-overview.md": ENGLISH, "docs/record.md": RECORD}
    for relative, text in english.items():
        write(tmp_path, relative, text)
    write(tmp_path, "docs/02-unrowed.md", UNROWED)
    rows = (
        mirrored
        if mirrored is not None
        else [mirrored_row("README.md", ENGLISH), mirrored_row("docs/01-overview.md", ENGLISH)]
    )
    exc = (
        exceptions
        if exceptions is not None
        else [exception_row("docs/record.md", "A dated record, not a spec.")]
    )
    write(tmp_path, manifest, ledger_text(rows, exc, russian))
    return tmp_path


def settings(manifest: str = MANIFEST) -> DocDrift:
    return DocDrift(manifest_path=manifest)


def stated(report: Report) -> dict[str, str]:
    return {answer.path: answer.state for answer in report.answers}


def snapshot(root: Path) -> dict[str, str]:
    """Every file under `root`, by path and hash — what a reader must leave alone."""

    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# --- answers-per-row ----------------------------------------------------------


def test_every_mirrored_file_is_answered_by_name(tmp_path: Path) -> None:
    build(tmp_path)
    report = check(tmp_path, settings())

    rowed = {row.path for row in report.ledger.mirrored}
    assert rowed == {"README.md", "docs/01-overview.md"}
    assert rowed <= set(stated(report)), "a mirrored original went unanswered"
    assert {stated(report)[path] for path in rowed} == {"synced"}

    text = doc_drift.render(report, settings())
    for path in rowed:
        assert path in text, f"the report never names {path}"
    assert f"{len(rowed)} mirrored originals" in text


def test_an_edited_english_file_is_drift_and_says_which_way(tmp_path: Path) -> None:
    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    report = check(tmp_path, settings())

    assert stated(report)["docs/01-overview.md"] == "drift"
    assert stated(report)["README.md"] == "synced"

    answer = next(a for a in report.answers if a.path == "docs/01-overview.md")
    assert answer.row is not None
    assert answer.row.sha256 == sha(ENGLISH), "the ledger's own value was lost"
    assert answer.current_sha256 == sha(DRIFTED), "the file's real value was not read"

    text = doc_drift.render(report, settings())
    assert sha(ENGLISH) in text and sha(DRIFTED) in text


def test_an_english_doc_with_no_row_is_answered_too(tmp_path: Path) -> None:
    """Note B 7: the ledger's "a new doc needs a row here" needed a reader."""

    build(tmp_path)
    assert stated(check(tmp_path, settings()))["docs/02-unrowed.md"] == "unrowed"
    assert "docs/02-unrowed.md" in doc_drift.render(check(tmp_path, settings()), settings())


def test_the_ledgers_exception_table_is_the_only_exception_list(tmp_path: Path) -> None:
    """No name is hardcoded here, and nothing unlisted is excused.

    `docs/written-by-hand.md` is excused in this fixture *only* because the
    ledger says so; a reader with the real exception names baked in would excuse
    it here and excuse nothing in the next repository.
    """

    build(
        tmp_path,
        mirrored=[mirrored_row("README.md", ENGLISH)],
        exceptions=[exception_row("docs/written-by-hand.md", "Nothing to mirror here.")],
    )
    write(tmp_path, "docs/written-by-hand.md", RECORD)
    report = check(tmp_path, settings())

    assert "docs/written-by-hand.md" in report.ledger.exceptions
    assert "docs/written-by-hand.md" not in stated(report)
    assert stated(report)["docs/record.md"] == "unrowed", (
        "an unlisted doc slipped past unrowed, so an exception list lives elsewhere"
    )


def test_the_russian_half_of_the_ledger_cannot_invent_a_row(tmp_path: Path) -> None:
    """Rows are the 64-hex column, never a heading: prose below it stays prose."""

    build(
        tmp_path,
        russian=(
            "## Русская половина\n\n"
            "| `docs/invented-by-prose.md` | строка переводческой прозы |\n\n"
            "| `docs/phantom.md` | слово вместо хеша | не дата |"
        ),
    )
    report = check(tmp_path, settings())

    assert {row.path for row in report.ledger.mirrored} == {"README.md", "docs/01-overview.md"}
    assert "docs/phantom.md" not in stated(report)


def test_a_row_whose_english_file_vanished_is_drift_not_a_crash(tmp_path: Path) -> None:
    build(tmp_path)
    (tmp_path / "docs" / "01-overview.md").unlink()
    report = check(tmp_path, settings())

    answer = next(a for a in report.answers if a.path == "docs/01-overview.md")
    assert answer.state == "drift"
    assert answer.current_sha256 is None
    text = doc_drift.render(report, settings())
    assert "docs/01-overview.md" in text and "no such file" in text


# --- drift-names-the-action ---------------------------------------------------


def test_drift_prints_the_card_add_that_pays_for_it(tmp_path: Path) -> None:
    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    report = check(tmp_path, settings())
    configured = settings()

    tokens = shlex.split(doc_drift.card_command(report, configured))
    head = shlex.split(configured.card_command)
    assert tokens[: len(head)] == head, "the printed program is not the configured one"

    flags = {token for token in tokens if token.startswith("--")}
    assert {"--project", "--actor", "--title", "--label", "--description"} <= flags

    def value_of(flag: str) -> str:
        return tokens[tokens.index(flag) + 1]

    assert value_of("--label") == configured.card_label == "docs-ru-sync"
    assert value_of("--project") == configured.card_project
    assert value_of("--actor") == configured.card_actor
    assert value_of("--min-level") == str(configured.card_min_level)
    assert value_of("--domain") == configured.card_domain
    assert value_of("--priority") == str(configured.card_priority)
    assert configured.card_label in value_of("--title")
    assert len(value_of("--title")) <= 80, "the title must fit limits.title_chars"

    description = value_of("--description")
    assert "docs/01-overview.md" in description, "the drifted path is not carried"
    assert sha(DRIFTED) in description, "the current hash is not carried"
    assert sha(ENGLISH) in description, "the ledger's value is not carried"
    assert DATE in description, "the translated-on date is not carried"
    assert MANIFEST in description and doc_drift.CHECKER_COMMAND in description
    assert "README.md state=" not in description, "a synced file was reported as owed"


def test_the_report_carries_the_command_on_one_line_and_says_it_is_not_run(
    tmp_path: Path,
) -> None:
    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    configured = settings()
    command = doc_drift.card_command(check(tmp_path, configured), configured)
    text = doc_drift.render(check(tmp_path, configured), configured)

    assert "\n" not in command, "the printed invocation has to be one paste"
    assert command in text.splitlines(), "the report does not print what it built"
    assert "uv run kabanai card add" in command
    assert "never runs it" in text


def test_the_manifest_path_is_a_setting_not_a_literal(tmp_path: Path) -> None:
    build(tmp_path, manifest="translation/LEDGER.md")
    assert stated(check(tmp_path, settings("translation/LEDGER.md")))["README.md"] == "synced"
    with pytest.raises(CheckerError):
        check(tmp_path, settings())


# --- exit codes ---------------------------------------------------------------


def test_drift_exits_zero_and_a_broken_ledger_does_not(tmp_path: Path, monkeypatch) -> None:
    """Note A 2: a pass that reports debt is not a failed build; a broken ledger is."""

    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    monkeypatch.chdir(tmp_path)
    assert doc_drift.main([]) == 0

    (tmp_path / MANIFEST).unlink()
    assert doc_drift.main([]) == 1

    write(tmp_path, "docs/03-synced.md", ENGLISH)
    half_a_row = f"| `docs/03-synced.md` | `{sha(ENGLISH)}` | soon |"
    write(tmp_path, MANIFEST, ledger_text([half_a_row], []))
    assert doc_drift.main([]) == 1


def test_a_row_that_cannot_be_parsed_names_the_line_it_stood_on(tmp_path: Path) -> None:
    build(tmp_path)
    cut_short = f"| `docs/01.md` | `{sha(ENGLISH)}` |"
    write(tmp_path, MANIFEST, ledger_text([mirrored_row("README.md", ENGLISH), cut_short], []))
    with pytest.raises(CheckerError) as caught:
        check(tmp_path, settings())
    message = str(caught.value)
    assert MANIFEST in message, "the refusal does not say which file is broken"
    assert ":6:" in message, "the refusal does not say which line: " + message
    assert "hash but no" in message


def test_two_rows_for_one_file_refuse_to_be_guessed(tmp_path: Path) -> None:
    build(tmp_path)
    write(
        tmp_path,
        MANIFEST,
        ledger_text(
            [mirrored_row("README.md", ENGLISH), mirrored_row("README.md", DRIFTED, "2026-02-02")],
            [],
        ),
    )
    with pytest.raises(CheckerError, match=r"two rows name README\.md"):
        check(tmp_path, settings())


def test_a_flag_the_card_did_not_ask_for_is_refused(tmp_path: Path, monkeypatch) -> None:
    """No `--strict`: note A says so, and a hook's typo must not pass silently."""

    build(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert doc_drift.main(["--strict"]) == 1


def test_the_label_it_prints_comes_from_a_setting(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No magic strings: one env key changes what the machinery would open."""

    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KABANAI_DOC_DRIFT__CARD_LABEL", "docs-cs-sync")
    assert doc_drift.main([]) == 0
    assert "docs-cs-sync" in capsys.readouterr().out


# --- the checker edits nothing ------------------------------------------------


def test_the_pass_reads_and_writes_nothing(tmp_path: Path) -> None:
    """`answers-per-row` ends with "writes nothing anywhere": proven by hash, not claim."""

    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    write(tmp_path, "data/kabanai.sqlite", "not a board, a tripwire")
    before = snapshot(tmp_path)

    doc_drift.render(check(tmp_path, settings()), settings())

    assert snapshot(tmp_path) == before, "a reader changed the tree it read"


def test_no_database_is_reachable_from_a_reader(tmp_path: Path, monkeypatch) -> None:
    """A board path pointed at and never produced, plus an import guard.

    `KABANAI_DB` is where a board read would go if this tool made one. The guard
    is on the import list rather than on the prose: a reader whose whole contract
    is that it prints text must not acquire a driver, and the file names of this
    repository's live board stay untouched.
    """

    build(tmp_path)
    write(tmp_path, "docs/01-overview.md", DRIFTED)
    board = tmp_path / "board.sqlite"
    monkeypatch.setenv("KABANAI_DB", str(board))
    monkeypatch.chdir(tmp_path)
    assert doc_drift.main([]) == 0
    assert not board.exists(), "the checker opened a store"

    tree = ast.parse(Path(doc_drift.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    banned = ("sqlite", "sqlalchemy", "subprocess", "alembic", "git", "http", "socket")
    assert not [name for name in imported if name.startswith(banned)], imported
    assert not [name for name in imported if name.startswith("kabanai.modules")], imported


# --- schema-assertion-moves ---------------------------------------------------


DDL_ENGLISH = """# Data model

```sql
CREATE TABLE cards (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    title_en TEXT NOT NULL,
    stage TEXT NOT NULL
);

CREATE INDEX ix_cards_stage ON cards (stage);
```

Prose around it.
"""

#: The mirror fell behind by one column and one index while the English hash held.
DDL_MIRROR = """# Модель данных

```sql
CREATE TABLE cards (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    stage TEXT NOT NULL
);
```

Текст вокруг.
"""


def test_the_ddl_pair_is_compared_by_name_and_reported(tmp_path: Path) -> None:
    """The coverage the deleted assertion carried, now reporting instead of raising.

    The row is `synced` — the English hash still matches — and the parity half
    still finds the difference. That is the case a hash cannot see: a mirror
    translated from the right bytes that lost a column on the way.
    """

    build(tmp_path)
    write(tmp_path, "docs/03-data-model.md", DDL_ENGLISH)
    write(tmp_path, "docs/ru/03-data-model.md", DDL_MIRROR)
    write(
        tmp_path,
        MANIFEST,
        ledger_text(
            [
                mirrored_row("README.md", ENGLISH),
                mirrored_row("docs/03-data-model.md", DDL_ENGLISH),
            ],
            [
                exception_row("docs/01-overview.md", "Prose only."),
                exception_row("docs/record.md", "A record."),
            ],
        ),
    )
    report = check(tmp_path, settings())

    assert stated(report)["docs/03-data-model.md"] == "synced"
    pair = next(p for p in report.parity if p.english == "docs/03-data-model.md")
    assert pair.comparable and pair.differs
    assert pair.mirror == "docs/ru/03-data-model.md"
    assert pair.english_only == ("cards.title_en", "index:ix_cards_stage")
    assert pair.mirror_only == ()

    text = doc_drift.render(report, settings())
    assert "cards.title_en" in text and "index:ix_cards_stage" in text
    assert report.needs_a_card
    command = doc_drift.card_command(report, settings())
    assert "docs/03-data-model.md state=schema-parity" in command
    assert "cards.title_en,index:ix_cards_stage" in command


def test_a_pair_that_agrees_says_so_and_asks_for_nothing(tmp_path: Path) -> None:
    build(tmp_path)
    write(tmp_path, "docs/03-data-model.md", DDL_ENGLISH)
    write(tmp_path, "docs/ru/03-data-model.md", DDL_ENGLISH)
    write(
        tmp_path,
        MANIFEST,
        ledger_text(
            [
                mirrored_row("README.md", ENGLISH),
                mirrored_row("docs/01-overview.md", ENGLISH),
                mirrored_row("docs/03-data-model.md", DDL_ENGLISH),
            ],
            [
                exception_row("docs/record.md", "A dated record, not a spec."),
                exception_row("docs/02-unrowed.md", "Prose only, no reason to mirror it."),
            ],
        ),
    )
    report = check(tmp_path, settings())

    assert not report.parity_differs and not report.owed, stated(report)
    text = doc_drift.render(report, settings())
    assert "agree" in text and "nothing owed" in text
    assert "card add" not in text
