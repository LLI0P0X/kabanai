"""KBN-29: a verification report that cannot say how it went is refused.

docs/03 stores `attempts.verification_results` as `[{cmd,ok,output_ref}]` *as
REPORTED*, and the `review_queue` gate asks every declared command for `ok:
true` (docs/06, 07-gate). So an entry whose verdict slot is missing — or holds a
word that is not a verdict — cannot be stored at all: the CLI answers docs/06
`MALFORMED_ARGUMENT` and writes nothing, because a guessed `ok: false` would be
a failed verdict nobody reported and would strand the card. The *declaration*
grammar is a different one and stays as it was: `card add --verification cmd|note`
still takes two fields, a missing tail included.

The calls go through the CLI the way tests/test_board_walk.py does, so the
refusal is the one a human in a terminal actually sees.
"""

import asyncio
import json

from kabanai.core.db import readonly
from kabanai.modules.attempts.service import find_attempt
from kabanai.modules.cards.service import raw

#: One reported result, typed the way docs/03 keeps it.
GREEN = "uv run pytest -q|ok|pytest: 162 passed"


def _card_with_a_live_attempt(call) -> tuple[str, str]:
    """A card in `in_progress` holding a live lease: what a report is owed to."""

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
            "report a verification result honestly",
            "--verification",
            "uv run pytest -q|the card's own suite",
        ]
    )
    assert code == 0, f"the board refused the card: {err}"
    key = str(card["key"])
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
    return key, str(claimed["attempt"])


def _stored(attempt: str) -> dict:
    """The attempt row as the board actually holds it: status and stored report."""

    async def _read() -> dict:
        async with readonly() as conn:
            row = await find_attempt(conn, attempt)
        return {
            "status": str(row.status),
            "reported": json.loads(row.verification_results),
        }

    return asyncio.run(_read())


def _complete(call, attempt: str, *entries: str) -> tuple[int, dict, str]:
    argv = ["attempt", "complete", attempt, "--outcome", "success"]
    for one in entries:
        argv += ["--verification", one]
    return call(argv)


def test_a_two_field_entry_refuses_and_stores_nothing(call, refusal_code) -> None:
    """`cmd|note` typed into the verdict slot: no verdict, so no write (item 1)."""

    key, attempt = _card_with_a_live_attempt(call)
    entry = "uv run pytest -q|the suite is green"
    code, _body, err = _complete(call, attempt, entry)

    assert code == 1, "a two-field entry must not be accepted as a report"
    assert refusal_code(err) == "MALFORMED_ARGUMENT"
    assert "cmd|ok|output_ref" in err, "the refusal must name the expected order"
    assert entry in err, "the refusal must quote the entry it refused"
    row = _stored(attempt)
    assert row["status"] == "leased", "the refused report must not close the attempt"
    assert row["reported"] == [], "the refused report must store nothing at all"

    # The refusal costs the caller nothing they cannot redo: the card still
    # declares `uv run pytest -q`, and that same command, reported ok in the
    # three-field shape, closes the attempt and carries the card into
    # `review_queue` — the gate reads the verdict the refusal protected.
    code, _body, err = _complete(call, attempt, GREEN)
    assert code == 0, f"a legal report was refused: {err}"
    assert _stored(attempt)["reported"] == [
        {"cmd": "uv run pytest -q", "ok": True, "output_ref": "pytest: 162 passed"}
    ]
    code, moved, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            "llipox",
            "--reason",
            "the suite is green",
        ]
    )
    assert code == 0, f"the report did not carry the card into review_queue: {err}"
    assert moved["stage"] == "review_queue"


def test_the_verdict_slot_accepts_only_verdicts(call, refusal_code) -> None:
    """An `ok` slot that is neither a verdict nor its negative refuses (item 2)."""

    _key, attempt = _card_with_a_live_attempt(call)
    for entry in (
        "uv run pytest -q|maybe|pytest-1",
        "uv run pytest -q|OK|pytest-1",
        "uv run pytest -q|the suite is green|pytest-1",
        "uv run pytest -q|  |pytest-1",
    ):
        code, _body, err = _complete(call, attempt, entry)
        assert code == 1, f"a non-verdict ok slot was read as a report: {entry}"
        assert refusal_code(err) == "MALFORMED_ARGUMENT", entry
        body = json.loads(err)["error"]
        legal = [str(word) for word in body["legal"]]
        assert {"ok", "true", "yes", "false", "no", "failed"} <= set(legal), entry
        assert "maybe" not in legal and "OK" not in legal, entry
        assert entry in err, f"the refusal did not quote {entry}"
    assert _stored(attempt)["reported"] == [], "a refused verdict slot stored something"

    # The negatives are verdicts: a real failure is stored as a real failure.
    code, _body, err = _complete(call, attempt, "uv run pytest -q|failed|2 failed")
    assert code == 0, f"a reported failure was refused: {err}"
    assert _stored(attempt)["reported"] == [
        {"cmd": "uv run pytest -q", "ok": False, "output_ref": "2 failed"}
    ]


def test_the_cli_answers_with_the_code_not_a_traceback(call, refusal_code) -> None:
    """The refusal arrives in the docs/06 shape, on stderr, exit 1 (item 3)."""

    _key, attempt = _card_with_a_live_attempt(call)
    code, body, err = _complete(call, attempt, "uv run pytest -q|the suite is green")

    assert code == 1
    assert body == {}, "a refusal prints its answer on stderr, not stdout"
    assert "Traceback" not in err, err
    assert "usage:" not in err, "argparse answered, not the board"
    assert json.loads(err) == {
        "error": {
            "code": "MALFORMED_ARGUMENT",
            "message": (
                "a reported verification result is cmd|ok|output_ref; "
                "'uv run pytest -q|the suite is green' fills 2 of its 3 fields"
            ),
            "legal": [
                "0",
                "1",
                "fail",
                "failed",
                "false",
                "no",
                "ok",
                "pass",
                "passed",
                "true",
                "yes",
            ],
            "details": {
                "entry": "uv run pytest -q|the suite is green",
                "expected": "cmd|ok|output_ref",
            },
        }
    }
    assert refusal_code(err) == "MALFORMED_ARGUMENT"


def test_the_declaration_shape_is_unchanged(call) -> None:
    """`card add --verification cmd|note` keeps two fields, tail optional (item 4)."""

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    code, _body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "declare verification the way card add takes it",
            "--verification",
            "uv run ruff check .|lint must stay clean",
            "--verification",
            "uv run pyright",
        ]
    )
    assert code == 0, f"the declaration grammar changed: {err}"

    async def _declared() -> list[dict]:
        async with readonly() as conn:
            fields = await raw(conn, card_ref="KBN-1")
        return list(fields["verification"])

    assert asyncio.run(_declared()) == [
        {"cmd": "uv run ruff check .", "note": "lint must stay clean"},
        {"cmd": "uv run pyright"},
    ]
