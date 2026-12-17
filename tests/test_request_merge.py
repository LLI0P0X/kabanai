"""KBN-79: the grant, the wrapper-executed merge, the dead edges.

The merge is authorized on the board and executed elsewhere. docs/07's Merging
section states the gate and the sequence; this file walks both halves on a real
board and a real git repository, plus the ledger work the merged report owes.

* **the-grant-validates** — `request_merge` refuses an unreviewed card (and a
  failed review is not a pass: the verdict word is read, not the event's mere
  presence), a caller without merge capacity (an L1 agent is `LEVEL_REQUIRED`;
  a human without the maintainer/owner role is `ROLE_REQUIRED`), a `risk=high`
  card asked of an agent (`ROLE_REQUIRED` — 07-merging's human-only rule), and a
  stack parent that is not merged (`ILLEGAL_MOVE` naming the parent by key). A
  valid grant returns the contract docs/07 names — `{base, branch}` — and writes
  nothing: the grant is a read (KBN-79 picture 1's recorded reading — the
  production review filing cannot land a pass before the merged report, so the
  test board *plants* the `review.done` event the grant reads, through the bus
  that validates its shape).
* **the-wrapper-executes** — the wrapper (`kabanai_worker.git.GitDuty`) performs
  the sequence docs/07 states on a real origin: fetch, no-ff merge with the
  message `merge: <KEY> <title>`, push the base, delete the branch (clone and
  origin), report merged with the head sha — and squashes nothing (the
  attempt-attributed commits stay in the base's history behind a two-parent
  merge commit). A merge whose push the host declines reports no state: the
  ledger keeps the `pushed` row, never a `merged` the sequence did not produce.
* **dead-edges-removed** — the merged report removes the `blocked_by` rows that
  point at the merged card (each a delete, the successor's `updated_at` bump and
  a `card.unlinked` row of the successor that held it, in the report's one
  transaction), and a ledger row is never rewritten after the fact: a second
  report on a `done` card's branch is refused `ILLEGAL_MOVE` and the row reads
  back byte-identical, because docs/02's correction is a new card, not a repair.
* **the-server-stays-a-ledger** — proved in tests/test_no_git.py, which still
  reads every shipped server module: the grant is a read of the ledger and the
  review event, the merge runs in `worker/` (the guard does not read it), and
  the `done` gate still reads the ledger, never a repository.

The wire helper is the one tests/test_reviews_module.py uses; the real-repository
and `DoorBoard` helpers are the ones tests/test_wrapper_git.py builds.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.events.bus import feed, publish
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.cards.service import find_card, list_rows, raw
from kabanai_worker.config import GitSettings, WorkerSettings
from kabanai_worker.git import GitDuty, GitError
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from test_wrapper_git import (
    PROJECT,
    CliCall,
    DoorBoard,
    _card,
    _git,
    _make_origin,
    _reject_pushes,
)

#: A synthetic attempt id for the wrapper's worktree directory naming.
ATTEMPT_ID = "01KBN79MERGE0000000000001"
#: The two shas a ledger row carries across the never-rewrite walk: the merged
#: report's, and the disproving second report's that must never land.
FIRST_SHA = "deadbeef" * 5
SECOND_SHA = "cafebabe" * 5


# --------------------------------------------------------------------------
# The wire, and the board's verbs from a test
# --------------------------------------------------------------------------


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One call over the wire, through a door of its own: the body it answered."""

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {token}"},
    )
    async with door.manager.run(), Client(
        streamable_http_client(f"{origin}{door.path}", http_client=http),
        raise_exceptions=True,
    ) as client:
        answer = await client.call_tool(tool, arguments)
    assert answer.structured_content is not None, "a handler answer reaches the client structured"
    return dict(answer.structured_content)


def _call(token: str, tool: str, arguments: dict) -> dict:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _raw(token: str, key: str) -> dict:
    """`get_card_raw` over the wire: the whole card, links and `updated_at` included."""

    return _call(token, "get_card_raw", {"card_key": key})


def _agent(call: CliCall, name: str, level: int) -> None:
    code, _body, err = call(["agent", "add", name, "--project", PROJECT, "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"


def _agent_token(call: CliCall, name: str, level: int) -> str:
    _agent(call, name, level)
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _human_token(call: CliCall, name: str, role: str) -> str:
    code, _body, err = call(["human", "add", name, "--project", PROJECT, "--role", role])
    assert code == 0, f"the board refused the human: {err}"
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _to_ready(call: CliCall, key: str) -> None:
    """The two legal moves that put a fresh card where a claim may reach it."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk-in: {key}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _claim(call: CliCall, key: str, producer: str) -> str:
    """The producer claims: the attempt row the review event names is real."""

    code, body, err = call(["attempt", "claim", key, "--actor", producer])
    assert code == 0, f"the board refused the claim: {err}"
    return str(body["attempt"])


def _link(call: CliCall, key: str, branch: str, actor: str) -> None:
    code, _body, err = call(["branch", "link", key, branch, "--base", "main", "--actor", actor])
    assert code == 0, f"the board refused the branch link: {err}"


def _flag_set(call: CliCall, key: str, actor: str, name: str, value: str) -> None:
    code, _body, err = call(["card", "flag", key, "--actor", actor, "--set", f"{name}={value}"])
    assert code == 0, f"the board refused the flag {name}: {err}"


def _events_of(call: CliCall, key: str) -> list:
    code, body, err = call(["events", "show", "--card", key])
    assert code == 0, f"the board refused the feed read: {err}"
    return body if isinstance(body, list) else []


async def _plant_review(key: str, verdict: str, attempt: str, reviewer: str) -> None:
    """Seed the `review.done` row the grant reads.

    The production filing cannot land a pass before the merged report — the
    `done` gate refuses the move and the one transaction rolls the review back
    (KBN-79 picture 1, the ordering circle) — so the test board plants the event
    the review service would have written. The bus validates the registered
    shape; the grant reads the verdict word and re-judges nothing.
    """

    async with transaction() as conn:
        card = await find_card(conn, key)
        who = await actor_of(conn, reviewer)
        await publish(
            conn,
            module="reviews",
            type="review.done",
            project_id=card.project_id,
            card_id=card.id,
            attempt_id=attempt,
            actor_id=who.id,
            payload={"attempt_id": attempt, "verdict": verdict, "items": []},
        )


async def _board_signature(key: str) -> tuple[int, str, int]:
    """Everything a granting call could write: the feed count, one card's exact
    `updated_at`, and the project's card count."""

    async with readonly() as conn:
        events = len(await feed(conn))
        card = await raw(conn, card_ref=key)
        rows = await list_rows(conn, project_ref=PROJECT)
    return events, card["updated_at"], len(rows)


# --------------------------------------------------------------------------
# Acceptance 1: the grant validates
# --------------------------------------------------------------------------


def test_an_unreviewed_card_is_refused(played, call) -> None:
    """No `review.done` pass on the card: the grant waits for the review the
    board owns, and refuses `ILLEGAL_MOVE` naming the card and the stage it read.
    """

    key = _card(call, "a card no review has passed")
    _to_ready(call, key)
    merger = _agent_token(call, "merger", 2)
    answer = _call(merger, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert answer["error"]["details"] == {"card": key, "stage": "ready"}, answer
    assert key in answer["error"]["message"], "the refusal did not name the card"


def test_a_failed_review_is_not_a_pass(played, call) -> None:
    """The grant reads the verdict word, not the event's mere presence: a card a
    review *failed* is refused exactly like an unreviewed one.
    """

    key = _card(call, "a card a review failed")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "fail", attempt, "llipox"))
    merger = _agent_token(call, "merger", 2)
    answer = _call(merger, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert answer["error"]["details"] == {"card": key, "stage": "in_progress"}, answer


def test_an_l1_caller_is_level_required(played, call) -> None:
    """The example the boundary carried, now the built tool's own: an L1 agent
    calling `request_merge` is refused `LEVEL_REQUIRED` by the board's check —
    the level docs/05's table bundles with `record_review` — never silently passed.
    """

    key = _card(call, "a card the L1 caller cannot merge")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "pass", attempt, "llipox"))
    l1 = _agent_token(call, "l1-merger", 1)
    answer = _call(l1, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "LEVEL_REQUIRED", answer
    assert answer["error"]["details"] == {"required": 2, "actual": 1}, answer


def test_a_human_without_the_role_is_refused(played, call) -> None:
    """A human who is not maintainer/owner carries no merge capacity: the
    refusal is `ROLE_REQUIRED` (06-conventions: a human role the move needs),
    with the legal set the caller can act on.
    """

    key = _card(call, "a card a member cannot merge")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "pass", attempt, "llipox"))
    member = _human_token(call, "member-human", "member")
    answer = _call(member, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "ROLE_REQUIRED", answer
    assert answer["error"]["legal"] == ["maintainer", "owner"], answer
    assert answer["error"]["details"] == {"role": "member"}, answer


def test_risk_high_is_refused_of_an_agent_but_not_of_a_maintainer(played, call) -> None:
    """`risk=high` is human only (07-merging): an agent is `ROLE_REQUIRED`, and
    a maintainer human may merge it — human-only, not human-never.
    """

    key = _card(call, "a risky card")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "pass", attempt, "llipox"))
    branch = f"kaban/{key}-risky-merge"
    _link(call, key, branch, "producer")
    _flag_set(call, key, "llipox", "risk", "high")

    agent = _agent_token(call, "risky-merger", 2)
    answer = _call(agent, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "ROLE_REQUIRED", answer
    assert answer["error"]["details"] == {"risk": "high"}, answer

    maintainer = _human_token(call, "merge-maint", "maintainer")
    granted = _call(maintainer, "request_merge", {"card_key": key})
    assert granted == {"base": "main", "branch": branch}, granted


def test_an_unmerged_stack_parent_is_refused(played, call) -> None:
    """The stacked-graph order: a card an open `blocked_by` link still holds —
    the target not `done` — is refused `ILLEGAL_MOVE` naming every such target
    by key, the claim gate's shape (docs/02 derives blocking from the target's stage).
    """

    parent = _card(call, "the parent that is not merged")
    _to_ready(call, parent)
    key = _card(call, "the stacked child")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "pass", attempt, "llipox"))
    _flag_set(call, key, "llipox", "blocked_by", parent)

    merger = _agent_token(call, "stack-merger", 2)
    answer = _call(merger, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert answer["error"]["details"] == {"blocked_by": [parent]}, answer
    assert parent in answer["error"]["message"], "the refusal did not name the parent"


def test_a_card_with_no_branch_is_a_conflict(played, call) -> None:
    """The contract names a branch; a card carrying none has nothing to merge,
    and the refusal names the verb that records one first (the
    `report_branch_state` row's shape for a branch the card never linked).
    """

    key = _card(call, "a card with no branch")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "pass", attempt, "llipox"))
    merger = _agent_token(call, "branchless-merger", 2)
    answer = _call(merger, "request_merge", {"card_key": key})
    assert answer["error"]["code"] == "CONFLICT", answer
    assert "link_branch" in answer["error"]["message"], answer


def test_a_valid_grant_returns_the_contract_and_writes_nothing(played, call) -> None:
    """The grant a merge waits for: review passed, a merge-capable caller, the
    stack resolved, a branch linked — and the contract docs/07 names comes back
    `{base, branch}`. The grant is a read: the board is silent across it.
    """

    key = _card(call, "a card the grant is valid for")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    asyncio.run(_plant_review(key, "pass", attempt, "llipox"))
    branch = f"kaban/{key}-the-grant"
    _link(call, key, branch, "producer")

    merger = _agent_token(call, "merger", 2)
    before = asyncio.run(_board_signature(key))
    answer = _call(merger, "request_merge", {"card_key": key})
    after = asyncio.run(_board_signature(key))
    assert answer == {"base": "main", "branch": branch}, answer
    assert before == after, "a grant that hands back a contract wrote something anyway"


# --------------------------------------------------------------------------
# Acceptance 3: the dead edges, and the row that is never rewritten
# --------------------------------------------------------------------------


def test_the_merged_report_removes_the_dead_edges(played, call) -> None:
    """On the `merged` report the `blocked_by` rows that point at the merged card
    go — dead edges, cleaned up in the report's own transaction (docs/07-merging,
    KBN-79). Each removal is the successor's delete, its `updated_at` bump and a
    `card.unlinked` row of it; the merged card's own row is not touched (a state
    report never touches the card), and eligibility never waited on the removal.
    """

    token = str(played["tokens"]["kaban"])  # llipox, the project owner
    merged = _card(call, "the card that gets merged")
    _to_ready(call, merged)
    _agent(call, "producer", 1)
    _claim(call, merged, "producer")
    branch = f"kaban/{merged}-dead-edges"
    _link(call, merged, branch, "producer")
    successor_one = _card(call, "successor one")
    successor_two = _card(call, "successor two")
    _flag_set(call, successor_one, "llipox", "blocked_by", merged)
    _flag_set(call, successor_two, "llipox", "blocked_by", merged)

    merged_id = _raw(token, merged)["id"]
    one_before = _raw(token, successor_one)["updated_at"]
    two_before = _raw(token, successor_two)["updated_at"]
    merged_before = _raw(token, merged)["updated_at"]

    code, _body, err = call(
        ["branch", "report", merged, branch, "merged", FIRST_SHA, "--actor", "producer"]
    )
    assert code == 0, f"the board refused the merged report: {err}"

    # The dead edges are gone — read back through the board's own read.
    assert _raw(token, successor_one)["links"] == [], "the dead edge stayed on the successor"
    assert _raw(token, successor_two)["links"] == [], "the dead edge stayed on the successor"
    # Each successor carries the `card.unlinked` row of the edge it held.
    for key in (successor_one, successor_two):
        unlinked = [row for row in _events_of(call, key) if row["type"] == "card.unlinked"]
        assert len(unlinked) == 1, f"{key} carries {len(unlinked)} card.unlinked rows"
        assert unlinked[0]["payload"] == {
            "type": "blocked_by",
            "to_card": merged_id,
            "reason": None,
        }, unlinked[0]["payload"]
    # The successors' `updated_at` bumped with the delete; the merged card's did
    # not move — the report never touches the card it reports on.
    assert _raw(token, successor_one)["updated_at"] != one_before
    assert _raw(token, successor_two)["updated_at"] != two_before
    assert _raw(token, merged)["updated_at"] == merged_before
    # And the ledger took the merged report the `done` gate will read.
    rows = _call(token, "get_branch", {"card_key": merged})["branches"]
    assert rows[0]["state"] == "merged" and rows[0]["branch"] == branch, rows


def test_a_ledger_row_is_never_rewritten_after_the_fact(played, call) -> None:
    """docs/02-rules, settled over KBN-1: `done` is final, and a branch report is
    not rewritten once the card it justified is closed. The card is walked to
    `done` the production way (the merged report first, then the pass the ledger
    gate accepts); a second report on its branch — git disproving the row — is
    refused `ILLEGAL_MOVE` naming the new-card correction, and the row reads back
    byte-identical: the old row stays as the record of what was believed.
    """

    token = str(played["tokens"]["kaban"])
    key = _card(call, "the card walked to done")
    _to_ready(call, key)
    _agent(call, "producer", 1)
    attempt = _claim(call, key, "producer")
    branch = f"kaban/{key}-never-rewrite"
    _link(call, key, branch, "producer")
    code, _body, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"
    code, _body, err = call(
        ["card", "move", key, "--to", "review_queue", "--actor", "producer", "--reason", "done"]
    )
    assert code == 0, f"the board refused the queue move: {err}"
    code, _body, err = call(
        ["card", "move", key, "--to", "in_review", "--actor", "llipox", "--reason", "reviewing"]
    )
    assert code == 0, f"the board refused the review move: {err}"
    code, _body, err = call(
        ["branch", "report", key, branch, "merged", FIRST_SHA, "--actor", "producer"]
    )
    assert code == 0, f"the board refused the merged report: {err}"
    # The pass: the merged row exists, so the ledger gate accepts the move to done.
    answer = _call(
        token,
        "record_review",
        {
            "card_key": key,
            "attempt_id": attempt,
            "items": [{"id": "a1", "pass": True}],
            "verdict": "pass",
        },
    )
    assert answer == {"key": key, "verdict": "pass", "stage": "done"}, answer

    frozen = _call(token, "get_branch", {"card_key": key})["branches"]
    assert frozen[0]["state"] == "merged" and frozen[0]["head_sha"] == FIRST_SHA, frozen
    # The disproving second report: refused, and the row is not rewritten.
    code, _body, err = call(
        ["branch", "report", key, branch, "merged", SECOND_SHA, "--actor", "producer"]
    )
    assert code != 0, "a report rewrote the ledger row of a done card"
    refusal = json.loads(err)
    assert refusal["error"]["code"] == "ILLEGAL_MOVE", refusal
    assert "new card" in refusal["error"]["message"], refusal["error"]["message"]
    assert _call(token, "get_branch", {"card_key": key})["branches"] == frozen, (
        "the ledger row was rewritten after the fact"
    )


# --------------------------------------------------------------------------
# Acceptance 2: the wrapper executes the granted merge
# --------------------------------------------------------------------------


@dataclass
class Env:
    """One test's world: the board walk, a real git origin, and the wrapper."""

    call: CliCall
    board: DoorBoard
    duty: GitDuty
    origin: Path
    cache_dir: Path


@pytest.fixture
def env(played: dict[str, object], call: CliCall, tmp_path: Path) -> Env:
    """The kaban project (from `played`), an agent the wrapper acts as, a real
    origin, and a `GitDuty` wired to the in-process door (tests/test_wrapper_git.py).
    """

    code, _body, err = call(["agent", "add", "wrapper-dev", "--project", PROJECT, "--level", "2"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", PROJECT, "--actor", "wrapper-dev"])
    assert code == 0, f"the board refused to mint a token: {err}"
    token = str(body["token"])
    origin = _make_origin(tmp_path)
    cache_dir = tmp_path / "cache"
    settings = WorkerSettings(
        git=GitSettings(repo_cache_dir=str(cache_dir), git_hosts={PROJECT: str(origin)})
    )
    board = DoorBoard(token)
    duty = GitDuty(settings, board, project=PROJECT)
    return Env(call=call, board=board, duty=duty, origin=origin, cache_dir=cache_dir)


def _ref_in(clone: Path, ref: str) -> bool:
    """Whether `ref` resolves in `clone` — the test's own read of the branch's fate."""

    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", ref], cwd=clone, capture_output=True
    )
    return proc.returncode == 0


def test_the_wrapper_executes_the_granted_merge(env: Env) -> None:
    """The sequence docs/07 states, on a real origin: fetch, no-ff merge with the
    message `merge: <KEY> <title>`, push the base, delete the branch (clone and
    origin), report merged with the head sha — and squash nothing.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> dict[str, Any]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        (prepared.worktree / "NOTES.md").write_text("the work\n", encoding="utf-8")
        _git(["add", "NOTES.md"], cwd=prepared.worktree)
        _git(["commit", "-q", "-m", f"kaban({key}): record the work"], cwd=prepared.worktree)
        work_head = _git(["rev-parse", "HEAD"], cwd=prepared.worktree).strip()
        finish = await env.duty.finish(prepared, key, ATTEMPT_ID)
        contract = {"base": "main", "branch": prepared.branch}
        result = await env.duty.execute_merge(key, contract)
        clone = prepared.clone
        return {
            "prepared": prepared,
            "work_head": work_head,
            "finish": finish,
            "result": result,
            "subject": _git(["log", "-1", "--format=%s"], cwd=clone).strip(),
            "parents": _git(["rev-list", "--parents", "-1", result.merge_sha], cwd=clone).split(),
            "log": _git(["log", "--format=%s", "main"], cwd=clone),
            "origin_main": _git(["rev-parse", "origin/main"], cwd=clone).strip(),
            "local_branch_gone": not _ref_in(clone, prepared.branch),
            "remote": _git(["ls-remote", "origin", prepared.branch], cwd=clone),
            "ledger": await env.board._call("get_branch", {"card_key": key}),
        }

    walked = asyncio.run(walk())
    prepared, result = walked["prepared"], walked["result"]

    # The merge message docs/07 names, and a two-parent merge commit: no-ff, no squash.
    assert walked["subject"] == f"merge: {key} upload retry mechanism", walked["subject"]
    assert len(walked["parents"]) == 3, f"the merge commit is not two-parent: {walked['parents']}"
    assert f"kaban({key}): record the work" in walked["log"], "the work commit was squashed away"
    # The head the report carries is the branch's head at merge time — the work
    # commit — and the base on the origin now holds the merge commit.
    assert result.head_sha == walked["work_head"] == walked["finish"].head_sha, result
    assert walked["origin_main"] == result.merge_sha, "the origin did not take the merge"
    # The branch is deleted: gone from the clone and from the origin.
    assert walked["local_branch_gone"], "the card branch is still in the clone"
    assert walked["remote"].strip() == "", (
        f"the card branch is still on the origin: {walked['remote']}"
    )
    # The ledger took the merged report with the head sha.
    rows = walked["ledger"]["branches"]
    assert len(rows) == 1, rows
    assert rows[0]["state"] == "merged", rows[0]
    assert rows[0]["head_sha"] == walked["work_head"], rows[0]
    assert rows[0]["base"] == "main", rows[0]
    assert prepared.branch == rows[0]["branch"], rows[0]


def test_a_failed_merge_reports_no_state(env: Env) -> None:
    """"A state it did not produce is never reported" (docs/07, KBN-76), extended
    to the merge: the host declines the push of the base, so the wrapper surfaces
    the failure and reports nothing — the ledger keeps the `pushed` row, never a
    `merged` the sequence did not earn.
    """

    key = _card(env.call, "upload retry mechanism")

    async def walk() -> tuple[Any, GitError | None, dict[str, Any]]:
        prepared = await env.duty.prepare(key, ATTEMPT_ID)
        (prepared.worktree / "NOTES.md").write_text("the work\n", encoding="utf-8")
        _git(["add", "NOTES.md"], cwd=prepared.worktree)
        _git(["commit", "-q", "-m", f"kaban({key}): record the work"], cwd=prepared.worktree)
        await env.duty.finish(prepared, key, ATTEMPT_ID)
        _reject_pushes(env.origin)  # the merge's push of the base is now declined
        error: GitError | None = None
        try:
            await env.duty.execute_merge(key, {"base": "main", "branch": prepared.branch})
        except GitError as exc:
            error = exc
        ledger = await env.board._call("get_branch", {"card_key": key})
        return prepared, error, ledger

    _prepared, error, ledger = asyncio.run(walk())
    assert error is not None, "a rejected merge push did not raise; the wrapper swallowed it"
    rows = ledger["branches"]
    assert len(rows) == 1, rows
    assert rows[0]["state"] == "pushed", (
        f"the ledger took a merged state the push did not produce: {rows[0]}"
    )