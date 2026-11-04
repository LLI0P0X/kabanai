r"""KBN-40: an acceptance item quoting a CLI example is re-cut by the separator.

The terminal types one entry per flag as a delimited value (docs/03-notes names
the grammar, docs/06-conventions carries the refusal). A raw split on the
separator destroys any entry that *quotes* the grammar: `--acceptance
'a1|an item quoting cmd\|note in its text|uv run pytest -q'` used to store a
`text` ending in a lone backslash and a `verify` that began with `note in its
text` — a card whose own acceptance item describes the CLI, filed as damage.

What this file pins, end to end (the argv the terminal receives, then the row the
board stored, read back through the board's own reads):

* **the last field keeps the remainder** — a `verify` holding a quoted
  alternation, a `note` holding two pipes, an entry with three separators against
  a three-field order: one entry, cut at its first two boundaries, exactly as
  before this card;
* **the counterexample row stays legal** — the `verify` KBN-39 stored on this
  board is pinned byte for byte, because that row is the reason "refuse anything
  with a surplus separator" is the wrong rule;
* **an escaped separator in a field before the last one lands as one literal
  separator**, at all four verbs whose entries carry named fields
  (`id|text|verify`, `cmd|note`, `path|note`, `cmd|ok|output_ref`), and `\\`
  lands as one backslash;
* **a backslash that is not one of the two declared escapes is verbatim** — the
  store is full of `\.` patterns, and a rule that ate them would be a worse bug
  than the cut it fixes;
* **an entry that declared an escape and still carries an unescaped surplus is
  refused** at the terminal with docs/06 `MALFORMED_ARGUMENT`, its `details`
  naming the entry, the expected field order and the offset the surplus separator
  sits at, `legal` naming the two escape spellings, and the column it refused
  byte-identical afterwards;
* **the declaration verbs keep a missing tail**, and the last present field of an
  entry is never rewritten — `grep -nE "x\|y" notes.md` typed whole stays the
  command its author typed.

The calls go through the CLI the way tests/test_board_walk.py does, so the cut
under test is the one a human in a terminal actually gets.
"""

import asyncio
import json

from kabanai.core.db import readonly
from kabanai.modules.attempts.service import find_attempt
from kabanai.modules.cards.service import raw

#: The verify command KBN-39 stored on this board, pinned exactly: a separator
#: inside a quoted alternation, in the last field of a three-field entry. Legal
#: before this card and legal after it, and the refusal this card adds must not
#: reach it.
STORED_ALTERNATION = '! grep -nE "answers nothing at|have not, so" README.md'


def _walk(call) -> str:
    """A project, a human and one card whose acceptance already carries a pipe."""

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    assert call(["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"])[0] == 0
    code, card, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "an entry quoting the grammar is not cut by the grammar",
            "--acceptance",
            "a1|the row as it was stored|" + STORED_ALTERNATION,
        ]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(card["key"])


def _fields(key: str) -> dict:
    """The stored row with its JSON columns parsed: the board's own read of itself."""

    async def _read() -> dict:
        async with readonly() as conn:
            return await raw(conn, card_ref=key)

    return asyncio.run(_read())


def _update(call, key: str, *flags: tuple[str, str]) -> tuple[int, dict, str]:
    """One `card update` naming list flags and their entries verbatim."""

    argv = ["card", "update", key, "--actor", "llipox"]
    for flag, entry in flags:
        argv += [flag, entry]
    return call(argv)


def _reported(attempt: str) -> list:
    """What `attempts.verification_results` holds, as the row holds it."""

    async def _read() -> list:
        async with readonly() as conn:
            row = await find_attempt(conn, attempt)
        return list(json.loads(row.verification_results))

    return asyncio.run(_read())


def _live_attempt(call, key: str) -> str:
    """Move the card to `ready` and claim it: a report is owed to a live lease."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            [
                "card",
                "move",
                key,
                "--to",
                stage,
                "--actor",
                "llipox",
                "--reason",
                "shaping the card",
            ]
        )
        assert code == 0, f"the board refused the move to {stage}: {err}"
    code, claimed, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the claim: {err}"
    return str(claimed["attempt"])


def test_the_last_field_keeps_every_separator_after_the_last_boundary(call) -> None:
    """Three separators against a three-field order is one entry, not three."""

    key = _walk(call)
    verify = 'grep -nE "left|right" notes.md'
    note = "where |two|pipes sit"
    code, _body, err = _update(
        call,
        key,
        ("--acceptance", "a2|an item whose verify holds an alternation|" + verify),
        ("--pointer", "docs/03-data-model.md|" + note),
    )
    assert code == 0, f"the terminal cut an entry it should have kept: {err}"
    row = _fields(key)
    assert row["acceptance"] == [
        {"id": "a2", "text": "an item whose verify holds an alternation", "verify": verify}
    ], f"the last field was re-cut: {row['acceptance']}"
    assert row["context_pointers"] == [{"path": "docs/03-data-model.md", "note": note}], (
        f"the pointer note was re-cut: {row['context_pointers']}"
    )


def test_the_entry_kbn39_stored_is_still_a_well_formed_entry(call) -> None:
    """The row whose separator made this card is pinned: legal before, legal now."""

    key = _walk(call)
    row = _fields(key)
    assert row["acceptance"] == [
        {"id": "a1", "text": "the row as it was stored", "verify": STORED_ALTERNATION}
    ], f"the grammar changed a row this board stores correctly: {row['acceptance']}"
    assert STORED_ALTERNATION.count("|") == 1, (
        "the pin is only a counterexample while its separator sits in the last field"
    )


def test_an_escaped_separator_before_the_last_field_lands_as_one_separator(call) -> None:
    """The quoted grammar becomes what it names, at each of the four verbs."""

    key = _walk(call)
    code, _body, err = _update(
        call,
        key,
        ("--acceptance", r"a3|an item quoting cmd\|note in its text|uv run pytest -q"),
        ("--acceptance", r"a4|a path like C:\\dir written in prose|uv run ruff check ."),
        ("--verification", r'grep -nE "answers nothing at\|have not" README.md|the note'),
        ("--pointer", r"docs/06-mcp-api\|md.md|the note keeps its own bytes"),
    )
    assert code == 0, f"the terminal cut an escaped entry: {err}"
    row = _fields(key)
    entry = {one["id"]: one for one in row["acceptance"]}
    assert entry["a3"]["text"] == "an item quoting cmd|note in its text", entry["a3"]
    assert entry["a3"]["verify"] == "uv run pytest -q", (
        f"the escaped separator moved the boundary into the tail: {entry['a3']}"
    )
    assert entry["a4"]["text"] == "a path like C:\\dir written in prose", entry["a4"]
    declared = row["verification"]
    assert declared == [
        {"cmd": 'grep -nE "answers nothing at|have not" README.md', "note": "the note"}
    ], f"a two-field cmd carrying an escaped separator was not stored: {declared}"
    assert row["context_pointers"] == [
        {"path": "docs/06-mcp-api|md.md", "note": "the note keeps its own bytes"}
    ], f"the pointer path lost its escaped separator: {row['context_pointers']}"


def test_a_reported_result_can_carry_an_alternation_in_its_cmd(call) -> None:
    """The verdict grammar stops swallowing the command it was handed."""

    key = _walk(call)
    attempt = _live_attempt(call, key)
    entry = r'grep -nE "answers nothing at\|have not" README\.md|ok|runs/probe.txt'
    code, _body, err = call(
        ["attempt", "complete", attempt, "--outcome", "success", "--verification", entry]
    )
    assert code == 0, f"the verdict grammar cut the cmd: {err}"
    assert _reported(attempt) == [
        {
            "cmd": 'grep -nE "answers nothing at|have not" README\\.md',
            "ok": True,
            "output_ref": "runs/probe.txt",
        }
    ], f"the reported result is not what was typed: {_reported(attempt)}"


def test_an_escaped_entry_with_a_surplus_separator_refuses_with_details(
    call, refusal_code
) -> None:
    """Declared grammar plus an unescaped extra boundary: refused, nothing written."""

    key = _walk(call)
    before = _fields(key)["acceptance"]
    entry = r"a1|text quoting cmd\|note|uv run pytest -q|and one separator too many"
    code, body, err = _update(call, key, ("--acceptance", entry))

    assert code == 1, f"a surplus separator was pushed into the last field: {body}"
    assert body == {}, "a refusal prints its answer on stderr, not stdout"
    assert "Traceback" not in err, err
    assert "usage:" not in err, "argparse answered, not the board"
    assert refusal_code(err) == "MALFORMED_ARGUMENT", err
    refusal = json.loads(err)["error"]
    position = entry.index("|and one separator too many")
    assert refusal["details"] == {
        "entry": entry,
        "expected": "id|text|verify",
        "position": position,
    }, f"the refusal did not name what the caller needs to fix: {refusal['details']}"
    assert entry[position] == "|", "the reported offset does not point at a separator"
    assert entry[refusal["details"]["position"]] == entry[position]
    assert set(refusal["legal"]) == {"\\|", "\\\\"}, (
        f"the refusal did not name the two escape spellings: {refusal['legal']}"
    )
    assert _fields(key)["acceptance"] == before, "a refused entry wrote something"


def test_a_backslash_that_is_not_a_declared_escape_stays_verbatim(call) -> None:
    r"""`\.` and friends are the store's own contents, not an escape."""

    key = _walk(call)
    code, _body, err = _update(
        call,
        key,
        (
            "--verification",
            r'grep -nE "answers nothing at\." README\.md|the pattern keeps its dots',
        ),
        ("--acceptance", r'a5|a regex \d+ and a \. in prose|grep -nE "x\." notes.md'),
    )
    assert code == 0, f"the terminal ate a backslash: {err}"
    row = _fields(key)
    assert row["verification"] == [
        {
            "cmd": 'grep -nE "answers nothing at\\." README\\.md',
            "note": "the pattern keeps its dots",
        }
    ], f"a non-escape backslash was rewritten: {row['verification']}"
    fifth = {one["id"]: one for one in row["acceptance"]}["a5"]
    assert fifth["text"] == r"a regex \d+ and a \. in prose", fifth
    assert fifth["verify"] == 'grep -nE "x\\." notes.md', fifth


def test_the_declaration_verbs_keep_a_missing_tail(call) -> None:
    """A short entry is still a short entry, and its last field is not rewritten."""

    key = _walk(call)
    code, _body, err = _update(
        call,
        key,
        ("--acceptance", "a6|text only"),
        ("--verification", r'grep -nE "x\|y" notes.md'),
        ("--pointer", "docs/09-architecture.md"),
    )
    assert code == 0, f"a declaration entry with a missing tail was refused: {err}"
    row = _fields(key)
    assert row["acceptance"] == [{"id": "a6", "text": "text only"}], row["acceptance"]
    assert row["verification"] == [{"cmd": 'grep -nE "x\\|y" notes.md'}], (
        f"the whole-entry command was rewritten: {row['verification']}"
    )
    assert row["context_pointers"] == [{"path": "docs/09-architecture.md"}], row["context_pointers"]
