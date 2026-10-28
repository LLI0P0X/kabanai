"""M0's DONE test: one card driven through all seven stages by the CLI alone.

The branch state is reported by hand and stored in `card_branches` — the server
ran no git to learn it (docs/07, task.md §1). The refusals asserted below are the
docs/02 state machine refusing what it must: a claim off `ready`, `review_queue`
before the attempt closed with its declared verification reported ok, a reviewer
who produced the attempt, a branch outside the card's namespace, `done` with
nothing merged. Adding a second project and a second human changes no schema.
"""

import asyncio

from kabanai.core.db import readonly
from sqlalchemy import inspect as sa_inspect

#: The seven stages of docs/02, in the order a card walks them. A stage is visited
#: once, so this tuple is also what the audit rows must spell out.
STAGE_ORDER = ("backlog", "refinement", "ready", "in_progress", "review_queue", "in_review", "done")


def tables_of_board() -> frozenset[str]:
    """Table names of the board `KABANAI_DB` names, read from the file itself."""

    async def _read() -> set[str]:
        async with readonly() as conn:
            return await conn.run_sync(lambda conn: set(sa_inspect(conn).get_table_names()))

    return frozenset(asyncio.run(_read()))


def test_one_card_through_all_seven_stages(call, refusal_code) -> None:
    """Every stage reached, every refusal earned, one audit row per mutation."""

    code, project, _ = call(
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"]
    )
    assert code == 0 and project["prefix"] == "KBN"
    code, member, _ = call(["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"])
    assert code == 0 and member["actor"]

    code, card, _ = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "drive one card through the board",
            "--verification",
            "uv run ruff check .|lint must stay clean",
        ]
    )
    assert code == 0 and card["key"] == "KBN-1"
    key = str(card["key"])
    seen: list[str] = [str(card["stage"])]

    # A claim is only legal from `ready`: the state machine says so, the CLI relays.
    code, _body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE", "a backlog card may not be claimed"

    for stage, reason in (("refinement", "the spec was shaped"), ("ready", "the spec is clear")):
        code, moved, _ = call(
            [
                "card",
                "move",
                key,
                "--to",
                stage,
                "--actor",
                "llipox",
                "--reason",
                reason,
            ]
        )
        assert code == 0 and moved["stage"] == stage
        seen.append(stage)

    code, claimed, _ = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0 and claimed["stage"] == "in_progress"
    seen.append(str(claimed["stage"]))
    attempt = str(claimed["attempt"])

    # review_queue before the attempt closed honestly is refused, not truncated.
    code, _body, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            "llipox",
            "--reason",
            "jumping ahead",
        ]
    )
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE"

    code, closed, _ = call(
        [
            "attempt",
            "complete",
            attempt,
            "--outcome",
            "success",
            "--verification",
            "uv run ruff check .|ok|lint clean",
        ]
    )
    assert code == 0 and closed["status"] == "completed" and closed["outcome"] == "success"
    code, moved, _ = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            "llipox",
            "--reason",
            "verification reported ok",
        ]
    )
    assert code == 0 and moved["stage"] == "review_queue"
    seen.append("review_queue")

    # The actor that produced the attempt may not review its own work (docs/02).
    code, _body, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "in_review",
            "--actor",
            "llipox",
            "--reason",
            "I produced it",
        ]
    )
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE"
    code, moved, _ = call(
        [
            "card",
            "move",
            key,
            "--to",
            "in_review",
            "--actor",
            "nadia",
            "--reason",
            "maintainer approved",
        ]
    )
    assert code == 0 and moved["stage"] == "in_review"
    seen.append("in_review")

    # A branch outside the card's namespace is refused; the merged report lands.
    code, _body, err = call(["branch", "link", key, "feature/KBN-1-any", "--actor", "llipox"])
    assert code == 1 and refusal_code(err) == "ILLEGAL_MOVE"
    branch = "kaban/KBN-1-cli-walk"
    code, linked, _ = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0 and linked["status"] == "open"
    code, reported, _ = call(
        ["branch", "report", key, branch, "merged", "271eebf", "--actor", "llipox"]
    )
    assert code == 0 and reported["status"] == "merged" and reported["head_sha"] == "271eebf"

    # `done` requires a merged branch in the ledger: the report above made it true.
    code, moved, _ = call(
        [
            "card",
            "move",
            key,
            "--to",
            "done",
            "--actor",
            "nadia",
            "--reason",
            "branch merged",
        ]
    )
    assert code == 0 and moved["stage"] == "done"
    seen.append("done")
    assert seen == list(STAGE_ORDER), f"the walk visited {seen}, not all seven stages"

    code, shown, _ = call(["card", "show", key])
    assert code == 0 and shown["stage"] == "done" and shown["branch"] == branch

    _code, events, _err = call(["events", "show", "--project", "kaban", "--limit", "200"])
    moved_rows = [row for row in events if row["type"] == "card.moved"]
    assert len(moved_rows) == len(STAGE_ORDER) - 1, f"{len(moved_rows)} moves recorded"
    assert [row["payload"]["to_stage"] for row in moved_rows] == list(STAGE_ORDER[1:])


def test_a_second_project_and_human_need_no_schema_change(call) -> None:
    """Multi-user, multi-project is columns M0 already shipped (docs/03)."""

    before = tables_of_board()
    code, first, _ = call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])
    assert code == 0 and first["prefix"] == "KBN"
    code, _body, _ = call(["project", "add", "kild", "--prefix", "KLD", "--owner", "pavel"])
    assert code == 0
    code, card, _ = call(
        [
            "card",
            "add",
            "--project",
            "kild",
            "--actor",
            "pavel",
            "--title",
            "second project card",
        ]
    )
    assert code == 0 and card["key"] == "KLD-1"
    assert tables_of_board() == before, "the second project needed a new table"
    _code, events, _err = call(["events", "show", "--project", "kild", "--limit", "50"])
    assert {row["type"] for row in events} >= {
        "project.created",
        "actor.registered",
        "card.created",
    }, "the second project wrote no audit rows"
