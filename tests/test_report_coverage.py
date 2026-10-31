"""KBN-33: an under-reported success costs one command, not a second attempt.

A card declares its verification commands (`cards.verification`, docs/03), and
the producer that reports `outcome=success` owes a report naming each of them.
A report that leaves one out is refused docs/06 `INCOMPLETE_VERIFICATION`
*before* the attempt row is written closed: the refusal stores nothing, the
lease stays live, and the actor runs the command it skipped and completes the
same `attempt_id`. That placement is the whole economy of the rule — a
completed attempt is an audit record with no amend verb, so the same gap found
after the close would cost the card a whole second attempt.

Three things the refusal deliberately does **not** do, each proven below:

- it does not ask a `failure` or `partial` report to cover anything (02-routing:
  the honest way out of trouble is a closed attempt plus a debrief);
- it does not read verdicts, only presence — a command reported `ok: false` was
  named honestly and closes, and the demand that each declared command
  *passed* stays with the `review_queue` door (02-rules), untouched;
- it does not retro-refuse: an already-closed attempt re-answers idempotently
  even when the retry's own report has a gap.

The calls go through the CLI the way tests/test_board_walk.py and
tests/test_verification_report.py do, so the refusal is the one an actor in a
terminal actually sees, and the declared set is the one the card row carries —
never a list written into a test or a setting.
"""

import asyncio
import json

from kabanai.core.db import readonly
from kabanai.modules.attempts.service import find_attempt

#: The two commands the card below declares, in the order `card add` wrote them.
RUFF = "uv run ruff check ."
PYRIGHT = "uv run pyright"
DECLARED = [RUFF, PYRIGHT]

GREEN_RUFF = f"{RUFF}|ok|no lint errors"
GREEN_PYRIGHT = f"{PYRIGHT}|ok|no type errors"


def _project(call) -> None:
    """The one project this test board needs (prefixes are unique per board)."""

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0


def _card_on_a_live_attempt(call, *verification: str) -> tuple[str, str]:
    """A card in `in_progress` under a live lease, declaring what it declares."""

    argv = [
        "card",
        "add",
        "--project",
        "kaban",
        "--actor",
        "llipox",
        "--title",
        "an under-reported success refuses at the close",
    ]
    for one in verification:
        argv += ["--verification", one]
    code, card, err = call(argv)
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
    """The attempt row as the board holds it: its life, verdict and stored report."""

    async def _read() -> dict:
        async with readonly() as conn:
            row = await find_attempt(conn, attempt)
        return {
            "status": str(row.status),
            "outcome": row.outcome,
            "reported": json.loads(row.verification_results),
        }

    return asyncio.run(_read())


def _complete(
    call, attempt: str, outcome: str = "success", *entries: str
) -> tuple[int, dict, str]:
    argv = ["attempt", "complete", attempt, "--outcome", outcome]
    for one in entries:
        argv += ["--verification", one]
    return call(argv)


def _move(call, key: str, to_stage: str) -> tuple[int, dict, str]:
    return call(
        [
            "card",
            "move",
            key,
            "--to",
            to_stage,
            "--actor",
            "llipox",
            "--reason",
            "walking the card through the stage that proves the rule",
        ]
    )


def test_a_success_with_a_gap_refuses_and_stores_nothing(call, refusal_code) -> None:
    """A success report naming one of two declared commands: refused, nothing written."""

    _project(call)
    _key, attempt = _card_on_a_live_attempt(
        call, f"{RUFF}|lint must stay clean", f"{PYRIGHT}|types must stay clean"
    )
    code, body, err = _complete(call, attempt, "success", GREEN_RUFF)

    assert code == 1, "a success report with a gap was accepted"
    assert refusal_code(err) == "INCOMPLETE_VERIFICATION"
    assert body == {}, "a refusal answers on stderr, not stdout"
    assert "Traceback" not in err, err
    assert "usage:" not in err, "argparse answered, not the board"

    assert json.loads(err) == {
        "error": {
            "code": "INCOMPLETE_VERIFICATION",
            "message": (
                "KBN-1 declares verification commands this report does not cover: "
                "['uv run pyright']"
            ),
            "details": {"missing": [PYRIGHT], "declared": DECLARED},
        }
    }, "the refusal must name the gap and the card's own set, and carry nothing else"

    # The refusal is a refusal, not a partial write: the attempt is still the
    # live lease and it holds no report at all.
    row = _stored(attempt)
    assert row["status"] == "leased", "the refused report closed the attempt anyway"
    assert row["reported"] == [], "the refused report stored something"


def test_the_gap_is_closed_in_place_on_the_same_attempt(call) -> None:
    """The cheap honest path: run the skipped command, re-send the same attempt."""

    _project(call)
    key, attempt = _card_on_a_live_attempt(
        call, f"{RUFF}|lint must stay clean", f"{PYRIGHT}|types must stay clean"
    )
    code, _body, _err = _complete(call, attempt, "success", GREEN_RUFF)
    assert code == 1, "the gap should have refused first"

    code, _body, err = _complete(call, attempt, "success", GREEN_RUFF, GREEN_PYRIGHT)
    assert code == 0, f"the full report on the same attempt was refused: {err}"
    row = _stored(attempt)
    assert row["status"] == "completed" and row["outcome"] == "success"
    assert [str(item["cmd"]) for item in row["reported"]] == DECLARED

    code, moved, err = _move(call, key, "review_queue")
    assert code == 0, f"the covered report did not carry the card into review_queue: {err}"
    assert moved["stage"] == "review_queue"


def test_an_honest_failure_closes_without_covering_the_declared_set(call) -> None:
    """`failure` and `partial` are never asked for coverage (02-routing)."""

    _project(call)
    key, attempt = _card_on_a_live_attempt(
        call, f"{RUFF}|lint must stay clean", f"{PYRIGHT}|types must stay clean"
    )
    code, _body, err = _complete(call, attempt, "failure", GREEN_RUFF)
    assert code == 0, f"a failure report with a gap was refused: {err}"
    row = _stored(attempt)
    assert row["status"] == "completed" and row["outcome"] == "failure"
    assert [str(item["cmd"]) for item in row["reported"]] == [RUFF]

    # An uncovered attempt still cannot open `review_queue`: the door below
    # asks for a success verdict, and that rule is untouched.
    code, _body, err = _move(call, key, "review_queue")
    assert code == 1
    assert "requires complete_attempt(outcome=success)" in json.loads(err)["error"]["message"]

    # `partial` is the same story, and so is a report that names nothing.
    _key2, attempt2 = _card_on_a_live_attempt(call, f"{RUFF}|lint must stay clean")
    code, _body, err = _complete(call, attempt2, "partial")
    assert code == 0, f"a partial outcome with no report at all was refused: {err}"
    assert _stored(attempt2)["outcome"] == "partial"


def test_a_reported_failure_closes_and_the_review_queue_door_still_refuses(
    call, refusal_code
) -> None:
    """Presence is not verdict: the close lets an honest `ok: false` through.

    The `review_queue` gate keeps its own rule and its own wording — this is
    the backstop KBN-33 promises not to weaken, so the assertion pins the
    message and the `declared`/`not_ok` pair it has carried since M1.
    """

    _project(call)
    key, attempt = _card_on_a_live_attempt(
        call, f"{RUFF}|lint must stay clean", f"{PYRIGHT}|types must stay clean"
    )
    code, _body, err = _complete(
        call, attempt, "success", GREEN_RUFF, f"{PYRIGHT}|failed|2 errors"
    )
    assert code == 0, f"a success report that named both commands was refused: {err}"
    assert _stored(attempt)["status"] == "completed"

    code, _body, err = _move(call, key, "review_queue")
    assert code == 1, "the review_queue door let a failing verdict through"
    assert refusal_code(err) == "ILLEGAL_MOVE"
    error = json.loads(err)["error"]
    assert "did not pass as reported" in error["message"]
    assert error["details"] == {"declared": DECLARED, "not_ok": [PYRIGHT]}


def test_a_closed_attempt_is_never_refused_retroactively(call) -> None:
    """Idempotency outranks coverage: a gappy retry of a closed attempt re-answers."""

    _project(call)
    _key, attempt = _card_on_a_live_attempt(
        call, f"{RUFF}|lint must stay clean", f"{PYRIGHT}|types must stay clean"
    )
    code, _body, err = _complete(call, attempt, "success", GREEN_RUFF, GREEN_PYRIGHT)
    assert code == 0, f"the full report was refused: {err}"

    code, body, err = _complete(call, attempt, "success", GREEN_RUFF)
    assert code == 0, f"a retry of a closed attempt was refused: {err}"
    assert body["status"] == "completed"
    # The retry's gappy report changed nothing: the stored record is still the
    # one the closing call wrote.
    assert [str(item["cmd"]) for item in _stored(attempt)["reported"]] == DECLARED


def test_a_card_that_declares_nothing_still_closes_clean(call) -> None:
    """The set comes off the card row: an empty declaration asks nothing."""

    _project(call)
    key, attempt = _card_on_a_live_attempt(call)
    code, _body, err = _complete(call, attempt, "success")
    assert code == 0, f"a card declaring no verification was asked for a report: {err}"
    assert _stored(attempt)["status"] == "completed"

    code, moved, err = _move(call, key, "review_queue")
    assert code == 0, f"an undeclared card was blocked from review_queue: {err}"
    assert moved["stage"] == "review_queue"
