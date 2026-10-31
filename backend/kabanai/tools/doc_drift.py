"""The doc-drift reader: which mirror is behind the English, and the card that owes it.

docs/09-external-work-services: documentation mirrors in a repository are
repository work, not board work. The repository carries the signal — a ledger of
English paths with the SHA-256 each mirror was translated from
(`doc_drift.manifest_path`, `docs/ru/TRANSLATION.md` here) — and this module is
the reader of that ledger that the same paragraph declares. It reads the ledger
and the English files and nothing else: no mirror text is quoted or interpreted
beyond the fenced block the parity comparison compares, no board, no database, no
git, and it starts no subprocess of its own.

Three answers per file (the ledger asks for the first two; the third is the hole
it leaves — it says "a new English doc under `docs/` needs a row here" and names
no reader of that sentence):

  ``synced``   the row's hash is still the file's hash;
  ``drift``    the row names bytes the file no longer carries — which includes a
               row whose English file has gone away, said plainly instead of
               crashing;
  ``unrowed``  an English doc inside the mirrored set with no row in either of
               the ledger's two tables.

Which files are mirrored and which are **deliberately not** both come from the
ledger alone (its second table, "Not mirrored, on purpose"): hardcoding the
exceptions here, or adding an exclusion setting, would put a second authority
next to the first and strand the *reason* for an exception where nobody reads it.
Rows are identified by their 64-hex hash column rather than by section heading,
so the Russian half of the ledger cannot invent a row this reader would obey.

It edits nothing, ever, and its exit code says what drift is: a lagging mirror is
the designed state (CLAUDE.md, and the ledger's own wording), so the process
exits 0 whenever the pass completed — drifted or not — and non-zero only when the
checker itself failed: no ledger, an unreadable ledger, a row it cannot parse, a
`doc_drift.card_title` that renders past the board's own title cap, a card
template naming a placeholder this checker does not fill, a flag it does not have.
A non-zero exit on drift is exactly what a commit hook would turn into coercion,
which is what this machinery exists to avoid.

On drift it prints — and never runs — the one ``kabanai card add`` invocation
that opens the ``docs-ru-sync`` card, carrying the drifted paths and the ledger's
own values. Both texts of that invocation are settings: ``doc_drift.card_title``
spells the title with ``{label}``/``{manifest}``/``{count}``/``{items}`` filled in,
``doc_drift.card_description`` the body, and the paths fill the second because the
first has a cap the board enforces. Opening that card is the repository side's
wiring (docs/09 names the commit hook, the CI job or the human as that wiring), and
running it from here would write board rows behind the operator's back.

Run it from the repository root:

    python -m kabanai.tools.doc_drift
"""

from __future__ import annotations

import hashlib
import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from kabanai.core.config import DocDrift, ProjectSettings, resolve_system_settings

#: This module's own entry point, as a card description should quote it. Which
#: runner wraps it (`uv run …`) belongs to the host, so the dotted path is the
#: fact worth carrying onto a card.
CHECKER_COMMAND = "python -m kabanai.tools.doc_drift"

#: The fence the schema-parity half compares. A mirror that translated the DDL
#: carries the same block, and a mirror whose SQL disagrees with its English is a
#: defect even in the case where the two hashes happen to agree.
SQL_FENCE = "```sql"

type State = Literal["synced", "drift", "unrowed"]

_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
_DATE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
_PATH_CELL = re.compile(r"\A`([^`\s|]+)`\Z")


class CheckerError(Exception):
    """The checker could not do its pass: no ledger, a row it cannot parse, a title
    template that overgrows the board's cap, a card template naming a placeholder it
    does not fill.

    This is the only condition that makes the process exit non-zero. A stale row
    is never one: a stale row is the report.
    """


@dataclass(frozen=True)
class Row:
    """One mirrored original: the path, and the bytes the mirror was made from."""

    path: str
    sha256: str
    translated_on: str


@dataclass(frozen=True)
class Ledger:
    """The two tables of the ledger: mirrored rows, and named exceptions."""

    manifest_path: str
    mirrored: tuple[Row, ...]
    exceptions: tuple[str, ...]


@dataclass(frozen=True)
class Answer:
    """What the checker says about one English file, and the values behind it."""

    path: str
    state: State
    row: Row | None
    current_sha256: str | None
    why: str

    @property
    def owed(self) -> bool:
        return self.state != "synced"


@dataclass(frozen=True)
class Parity:
    """One mirrored DDL pair compared mechanically, column and index names only.

    Names are what the moved `tests/test_migrations.py` assertion compared, so
    names are what this reports. And it reports: nothing here raises, because a
    mirror that fell behind its English is the state this machinery expects, and
    the developer who tripped over it is forbidden to edit the mirror.
    """

    english: str
    mirror: str
    english_only: tuple[str, ...]
    mirror_only: tuple[str, ...]
    comparable: bool
    why: str

    @property
    def differs(self) -> bool:
        return self.comparable and bool(self.english_only or self.mirror_only)


@dataclass(frozen=True)
class Report:
    """Everything the pass learned; the whole of what it writes is stdout."""

    ledger: Ledger
    answers: tuple[Answer, ...]
    parity: tuple[Parity, ...]

    @property
    def owed(self) -> tuple[Answer, ...]:
        return tuple(answer for answer in self.answers if answer.owed)

    @property
    def parity_differs(self) -> tuple[Parity, ...]:
        return tuple(pair for pair in self.parity if pair.differs)

    @property
    def needs_a_card(self) -> bool:
        return bool(self.owed or self.parity_differs)


# --- the DDL extraction, moved out of tests/test_migrations.py (KBN-12) -------
#
# Moved, not rewritten: `tests/test_migrations.py` still uses all three against
# the real `docs/03-data-model.md` and the real SQLite file, and the assertion
# that used to compare the two schema docs now lives in `parity_of` below, where
# it reports instead of turning a developer's suite red over a file that
# developer is forbidden to edit.

#: Words a line may start with that name no column: the documented SQL wraps
#: CHECK/UNIQUE/PRIMARY KEY clauses over several lines, and those continuations
#: are not columns either.
NOT_A_COLUMN = {"PRIMARY", "UNIQUE", "CHECK", "FOREIGN", "CONSTRAINT", "ON", "AND"}


def sql_lines(path: Path) -> list[str]:
    """The single ```sql fenced block of a schema doc, line by line."""

    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index(SQL_FENCE)
    end = lines.index("```", start + 1)
    return lines[start + 1 : end]


def documented_columns(sql: list[str]) -> dict[str, set[str]]:
    """Table -> column names, exactly as the documented SQL names them."""

    tables: dict[str, set[str]] = {}
    current: str | None = None
    for line in sql:
        statement = line.split("--", 1)[0].strip()
        if not statement:
            continue
        head, *rest = statement.split()
        if head == "CREATE":
            if rest[:1] == ["TABLE"]:
                current = rest[1].removesuffix("(")
                tables[current] = set()
            continue  # CREATE INDEX: an index names no column
        if statement.startswith(")"):
            current = None
            continue
        if current and head not in NOT_A_COLUMN and head[0].islower():
            tables[current].add(head)
    return tables


def documented_indexes(sql: list[str]) -> set[str]:
    """Index names the documented SQL asks for (SQLite spells them the same way)."""

    statements = [line.split("--", 1)[0].strip() for line in sql]
    indexed = [statement for statement in statements if statement.startswith("CREATE INDEX")]
    return {statement.split()[2] for statement in indexed}


def carries_sql_block(path: Path) -> bool:
    """Whether a doc holds the block `sql_lines` reads — asked before reading it."""

    return path.is_file() and SQL_FENCE in path.read_text(encoding="utf-8").splitlines()


def mirror_of(root: Path, relative: str, manifest: Path) -> Path:
    """The counterpart the ledger's own rule names: the same path under `docs/ru/`.

    `docs/03-data-model.md` → `docs/ru/03-data-model.md`, and `README.md` →
    `docs/ru/README.md`: the translation directory is the ledger's own directory,
    and a leading `docs/` is the tree both sides stand in, so it does not repeat.
    There is no setting for this, because the ledger says there is no choice.
    """

    parts = Path(relative).parts
    if parts[:1] == ("docs",):
        parts = parts[1:]
    return manifest.parent / Path(*parts) if parts else manifest


def relative_to_root(path: Path, root: Path) -> str:
    """How the report names a file: repo-relative whenever it is inside the repo."""

    return path.relative_to(root).as_posix() if root in path.parents else path.as_posix()


def parity_of(root: Path, row: Row, manifest: Path) -> Parity:
    """Compare the fenced DDL of a mirrored pair, by name, without raising."""

    english, mirror = root / row.path, mirror_of(root, row.path, manifest)
    name, mirror_name = relative_to_root(english, root), relative_to_root(mirror, root)
    if not english.is_file() or not mirror.is_file():
        missing = english if not english.is_file() else mirror
        return Parity(name, mirror_name, (), (), False, f"nothing to compare at {missing}")
    en_columns = documented_columns(sql_lines(english))
    ru_columns = documented_columns(sql_lines(mirror))
    en_names = {f"{t}.{c}" for t, columns in en_columns.items() for c in columns}
    ru_names = {f"{t}.{c}" for t, columns in ru_columns.items() for c in columns}
    for index in documented_indexes(sql_lines(english)):
        en_names.add(f"index:{index}")
    for index in documented_indexes(sql_lines(mirror)):
        ru_names.add(f"index:{index}")
    return Parity(
        english=name,
        mirror=mirror_name,
        english_only=tuple(sorted(en_names - ru_names)),
        mirror_only=tuple(sorted(ru_names - en_names)),
        comparable=True,
        why="",
    )


# --- reading the ledger -------------------------------------------------------


def _cells(line: str) -> list[str] | None:
    """The cells of a table row, or None when the line is not one this ledger owns.

    A line is a row only when its first cell is a single backticked path, which
    is what skips headers and `---` separators without naming either, and what
    keeps the ledger's Russian half — prose, no such rows — from speaking.
    """

    stripped = line.strip()
    if not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    cells = [cell.strip() for cell in stripped.strip("|").split("|")]
    return cells if cells and _PATH_CELL.match(cells[0]) else None


def _bare(cell: str) -> str:
    r"""A cell's value with its code-span backticks removed.

    The ledger writes paths and hashes as code spans — `| \`docs/03….md\` |
    \`36603f…\` | 2026-10-29 |` — and the hash has to be compared byte-for-byte
    with `hashlib`'s own hex, so the span markers are formatting and come off
    before anything is matched.
    """

    return cell.strip().strip("`").strip()


def load_ledger(manifest: Path, manifest_path: str) -> Ledger:
    """Both tables of the ledger, keyed by the 64-hex column, never by a heading.

    The mirrored set is exactly the rows carrying a hash and a date; the
    deliberate exceptions are the rows that name a path and carry no hash. A row
    that is neither, or that names one path twice, is a ledger this reader cannot
    answer from, and says so as a `CheckerError` naming the line it tripped on.
    """

    if not manifest.is_file():
        raise CheckerError(
            f"no translation ledger at {manifest_path} "
            "(doc_drift.manifest_path names it, and the file is not there)"
        )
    try:
        text = manifest.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - the message is the point, not the errno
        raise CheckerError(f"the ledger {manifest_path} could not be read: {exc}") from exc

    rows: list[Row] = []
    exceptions: list[str] = []
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        cells = _cells(line)
        if cells is None:
            continue
        first = _PATH_CELL.match(cells[0])
        assert first is not None  # _cells returned cells only because that cell matched
        target = first.group(1)
        if target in seen:
            raise CheckerError(
                f"{manifest_path}:{number}: two rows name {target}, so no single answer exists"
            )
        seen.add(target)
        hash_cell = _bare(cells[1]) if len(cells) > 1 else ""
        date_cell = _bare(cells[2]) if len(cells) > 2 else ""
        hashed = bool(_HEX64.match(hash_cell))
        if hashed and _DATE.match(date_cell):
            rows.append(Row(target, hash_cell, date_cell))
        elif not hashed:
            exceptions.append(target)
        else:
            raise CheckerError(
                f"{manifest_path}:{number}: the row for {target} carries a hash but "
                f"no translated-on date: {line}"
            )
    return Ledger(manifest_path, tuple(rows), tuple(exceptions))


def unrowed_set(root: Path, manifest: Path, ledger: Ledger) -> list[str]:
    """English docs the ledger has no row for at all, as repo-relative paths.

    The set the ledger owes an opinion about is every Markdown file at the
    repository root and under `docs/`, less the translation directory the ledger
    itself lives in: a mirror is not an original, and the ledger is not an
    original of anything. Which of the rest is deliberately unmirrored is the
    ledger's second table's business, not a list kept here and not a setting.
    """

    candidates = sorted(root.glob("*.md"))
    if (docs := root / "docs").is_dir():
        candidates += sorted(docs.rglob("*.md"))
    named = {row.path for row in ledger.mirrored} | set(ledger.exceptions)
    found: list[str] = []
    for path in candidates:
        if manifest.parent in path.parents:
            continue
        relative = path.relative_to(root).as_posix()
        if relative not in named:
            found.append(relative)
    return found


# --- the pass ----------------------------------------------------------------


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(root: Path, settings: DocDrift) -> Report:
    """Answer every mirrored file, plus the DDL parity of the pairs that have one."""

    manifest = root / settings.manifest_path
    ledger = load_ledger(manifest, settings.manifest_path)

    answers: list[Answer] = []
    for row in ledger.mirrored:
        english = root / row.path
        if not english.is_file():
            answers.append(Answer(row.path, "drift", row, None, "the row names no English file"))
            continue
        current = sha256_of(english)
        if current == row.sha256:
            answers.append(Answer(row.path, "synced", row, current, ""))
        else:
            answers.append(
                Answer(
                    row.path,
                    "drift",
                    row,
                    current,
                    "the English moved after the mirror was translated from it",
                )
            )
    answers.extend(
        Answer(path, "unrowed", None, None, "no row in either table of the ledger")
        for path in unrowed_set(root, manifest, ledger)
    )

    # Only a pair where one side really holds DDL has a parity to compare; the
    # prose mirrors would each add a "skipped" line nobody can act on.
    parity = tuple(
        parity_of(root, row, manifest)
        for row in ledger.mirrored
        if carries_sql_block(root / row.path)
        or carries_sql_block(mirror_of(root, row.path, manifest))
    )
    return Report(ledger, tuple(answers), parity)


# --- what it prints ----------------------------------------------------------


def _fact(part: str, given: str | None) -> str:
    return f"{part}={given}" if given is not None else f"{part}=none"


def card_items(report: Report) -> list[str]:
    """The drifted paths and the ledger's own values, as one fact-string per path.

    Field labels, never prose: the prose that belongs on a card is the setting
    `doc_drift.card_description` spells out, and this only fills its placeholder.
    The ledger's values are carried in full because the sync card's job is to
    re-hash against them, and a truncated hash cannot be checked.
    """

    items = [
        " ".join(
            [
                answer.path,
                f"state={answer.state}",
                _fact("manifest-sha256", answer.row.sha256 if answer.row else None),
                _fact("current-sha256", answer.current_sha256),
                _fact("translated-on", answer.row.translated_on if answer.row else None),
            ]
        )
        for answer in report.owed
    ]
    items += [
        " ".join(
            [
                pair.english,
                "state=schema-parity",
                _fact("mirror", pair.mirror),
                _fact("english-only", ",".join(pair.english_only) or "none"),
                _fact("mirror-only", ",".join(pair.mirror_only) or "none"),
            ]
        )
        for pair in report.parity_differs
    ]
    return items


def fill(template: str, setting: str, names: Mapping[str, object]) -> str:
    """One of the two operator-written card texts, with this checker's names filled in.

    Both texts are `str.format` templates the operator edits in a settings file, so
    the failure mode is theirs and not the code's: a typo, a plural, a placeholder
    borrowed from the *other* template. Left to `str.format`, that escapes as a bare
    `KeyError` — a traceback naming neither the setting to fix nor the names that do
    fill in, which is the one answer the operator could act on. Every other way this
    pass fails is a `CheckerError` carrying what to fix (docs/09), so this obeys the
    same contract: the refusal names the setting, the placeholder that was asked for,
    and the names *this* template takes. The two templates do not take the same
    names — `doc_drift.card_title` fills four, `doc_drift.card_description` three of
    them including `{checker}` — so the helper lists the names it was handed rather
    than a shared set, or the refusal about a broken description would point the
    operator at a `{label}` that would not fill in there either.

    Only an unknown *name* is refused here, which is what the card names. A template
    with a bare `{}` or a stray `}` reaches `str.format`'s `IndexError` and
    `ValueError` unchanged: those are the same call, but they are a different
    mistake, and nothing in docs/09 promises an answer for them yet.
    """

    try:
        return template.format(**names)
    except KeyError as exc:
        asked = str(exc.args[0]) if exc.args else ""
        raise CheckerError(
            f"{setting} names a placeholder this checker does not fill: {{{asked}}} — "
            f"that template fills "
            f"{', '.join(f'{{{name}}}' for name in names)}. Fix the template: the "
            "checker prints no card command rather than half a report."
        ) from exc


def card_title(report: Report, settings: DocDrift) -> str:
    """The sync card's title, spelled by `doc_drift.card_title` and never cut to fit.

    The bound is the board's own: `card add` calls `require_chars("card.title", …)`
    against `limits.title_chars`, whose value is read here from `ProjectSettings`
    rather than restated, so a longer title would be a printed command the board
    answers `BUDGET` for — a card the operator cannot open. Refusing that here is
    the same named failure as a broken ledger, and it points at the template, which
    is the thing that overgrew. The default names the ledger and not the drifted
    paths, so its width does not move however many files fall behind; `{label}`,
    `{manifest}` and `{count}` are all bounded by shape, and `{items}` is filled in
    as well — an operator may put every drifted path in the title, and pays for it
    with a refusal, which is the honest way to find out that it does not fit.
    """

    items = card_items(report)
    title = fill(
        settings.card_title,
        "doc_drift.card_title",
        {
            "label": settings.card_label,
            "manifest": settings.manifest_path,
            "count": len(items),
            "items": "; ".join(items),
        },
    )
    cap = ProjectSettings().limits.title_chars
    if len(title) > cap:
        raise CheckerError(
            f"doc_drift.card_title renders {len(title)} characters, over the "
            f"limits.title_chars cap of {cap}: {title} — the checker prints no "
            "command rather than one the board answers BUDGET for, and prints no "
            "half of the report either. Shorten the template: {label}, {manifest} "
            "and {count} are bounded shapes, {items} names every drifted path."
        )
    return title


def card_command(report: Report, settings: DocDrift) -> str:
    """The one paste that opens the translation card. Printed, never run.

    Title and description are both settings: the title is a template whose default
    cannot outgrow `limits.title_chars` however many files drift (see
    `card_title`), and the paths and the ledger's values ride in the description,
    whose cap is wide enough for them.
    """

    description = fill(
        settings.card_description,
        "doc_drift.card_description",
        {
            "items": "; ".join(card_items(report)),
            "manifest": settings.manifest_path,
            "checker": CHECKER_COMMAND,
        },
    )
    tokens = [
        *shlex.split(settings.card_command),
        "--project",
        settings.card_project,
        "--actor",
        settings.card_actor,
        "--title",
        card_title(report, settings),
        "--label",
        settings.card_label,
        "--domain",
        settings.card_domain,
        "--min-level",
        str(settings.card_min_level),
        "--priority",
        str(settings.card_priority),
        "--description",
        description,
    ]
    return shlex.join(tokens)


def render(report: Report, settings: DocDrift) -> str:
    """The human-facing report: one line per file, then the card that pays the debt."""

    ledger = report.ledger
    lines = [
        f"doc-drift: {ledger.manifest_path} — "
        f"{len(ledger.mirrored)} mirrored originals, "
        f"{len(ledger.exceptions)} not mirrored on purpose"
    ]
    width = max((len(answer.state) for answer in report.answers), default=6)
    for answer in report.answers:
        lines.append(f"  {answer.state:<{width}}  {answer.path}")
        if answer.state == "drift" and answer.row is not None:
            lines.append(f"      row {answer.row.sha256} translated-on {answer.row.translated_on}")
            lines.append(f"      current {answer.current_sha256 or 'no such file'}  {answer.why}")
        elif answer.why:
            lines.append(f"      {answer.why}")

    if report.parity:
        lines.append("schema parity (the fenced sql blocks, by name):")
        for pair in report.parity:
            if not pair.comparable:
                lines.append(f"  skipped  {pair.english}  {pair.why}")
            elif pair.differs:
                lines.append(f"  differs  {pair.english}  vs  {pair.mirror}")
                if pair.english_only:
                    lines.append(f"      only the English names: {', '.join(pair.english_only)}")
                if pair.mirror_only:
                    lines.append(f"      only the mirror names: {', '.join(pair.mirror_only)}")
            else:
                lines.append(f"  agree    {pair.english}  vs  {pair.mirror}")

    lines.append("")
    if not report.needs_a_card:
        lines.append("nothing owed: every mirrored English file still matches its row.")
        lines.append("exit 0 either way: a lagging mirror is a report, not a gate.")
        return "\n".join(lines)

    lines.append(
        f"a {settings.card_label} card is owed: "
        f"{len(report.owed)} original(s) behind, "
        f"{len(report.parity_differs)} DDL pair(s) disagreeing."
    )
    lines.append(
        "the board holds no repositories and runs no git (07-git-integration), so "
        "opening it is the repository side's wiring — paste this, or wire it into a "
        "hook; the checker never runs it itself:"
    )
    lines.append("")
    lines.append(card_command(report, settings))
    lines.append("")
    lines.append("exit 0: drift is a fact about a debt, never a failed build.")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the pass over the current directory; report on stdout; never write anything.

    No flags: note A forbids `--strict`, and the two things a caller could name
    (which repository, which ledger) are the working directory and
    `doc_drift.manifest_path`, so a caller that wants them moves and sets a key.
    Unknown arguments are refused rather than ignored — a hook that typos a flag
    should fail loudly, not silently start passing on the wrong thing.
    """

    extra = list(sys.argv[1:] if argv is None else argv)
    if extra:
        print(f"doc-drift: this checker takes no flags, so {extra} is noise", file=sys.stderr)
        return 1
    settings = resolve_system_settings().doc_drift
    try:
        report = check(Path.cwd(), settings)
        # Rendered before anything is printed: a pass that ends in a refusal has to
        # print no half of a report, so the whole text is built inside the guard.
        text = render(report, settings)
    except CheckerError as exc:
        print(f"doc-drift: {exc}", file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
