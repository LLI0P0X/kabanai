"""KBN-10: docs/02's failure-class routing, walked to the end for every class (docs/02-routing).

The table is the board's escalation map: a class names where the card lands and what
else the routing does. `too_hard` already has its own walk in tests/test_budget_caps.py,
which is why the six classes below are the ones this file adds — a table asserted one row
at a time is only a table when every row was walked.

The walk is the whole loop a producer runs and never sees: the card is shaped to
`ready`, an L2 agent claims it, the attempt fails and the debrief is filed with the
class, and the board is read back after. An L2 agent is needed because the routing move
is attributed to whoever produced the attempt (docs/02's table is the *agent's* next act:
the refiner that picks the card back has to be able to read it), and `refinement` is a
level-2 stage — a level-1 agent's debrief would roll the whole transaction back rather
than route, which is the refusal docs/06 wants, not a smaller table.

What the read-back proves, in the docs' own columns:

* the `Card goes to` column, for all seven rows, and the audit row that carries the move
  says the class it was routed as — the stage is not the only half that survives;
* the `Additional effect` column for `env`: one infra-fix card for two failures, the
  sources each blocked by it exactly once (the reuse is the point: docs/02 says "an open
  card labeled `infra-fix` is **reused**, else one is created");
* the `+ needs_human` half of the `access` row, and no such flag for any other class;
* the debrief landing **on the attempt row** (`failure_class`, `summary`, `suggestion`)
  rather than only in the event feed — the brief's reason is that `get_card` renders
  previous attempts from columns, so a debrief that exists only as an event row is lost
  by the next query that wants debriefs, and the payload text asserts the renderer reads
  those columns back;
* and the routing table the code holds against the table the doc holds, one name per
  class: a class in the doc with no stage in the code is a card the board cannot route.
"""

import asyncio
import json

import pytest
from kabanai.core.config import ProjectSettings
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.modules.attempts.models import FAILURE_CLASSES
from kabanai.modules.attempts.service import ROUTING_STAGE, history
from kabanai.modules.cards.service import find_card, list_stage, payload, raw
from kabanai.modules.projects.service import find_project, resolve

#: docs/02-routing's routing table, `failure_class` to stage, copied from the doc's rows.
DOCS02_DESTINATION = {
    "spec_unclear": "refinement",
    "too_hard": "ready",
    "test_fail": "ready",
    "env": "ready",
    "access": "ready",
    "timeout": "ready",
    "other": "ready",
}
#: docs/02's `Additional effect` column, read as two columns of the same table: only
#: `access` raises a flag ("`ready` + `needs_human`"), only `env` writes a link (the
#: `blocked_by` the infra-fix card owes). Every other class moves the card and nothing else.
ACCESS_FLAG = {"needs_human": True}
DOCS02_FLAG = {"access": ACCESS_FLAG}
DOCS02_LINK = frozenset({"env"})
ACCESS_FLAG = {"needs_human": True}
#: the six rows no other file walks; `too_hard` is walked in tests/test_budget_caps.py.
UNWALKED = tuple(name for name in DOCS02_DESTINATION if name != "too_hard")
#: the label docs/02's `env` row and attempts/service's `INFRA_FIX_LABEL` agree on.
INFRA_FIX = "infra-fix"
#: docs/02-routing's `spec_unclear` effect names the refiner as the reader, so the summary is
#: written as the sentence the next attempt would want, not as `f"summary for {cls}"`.
SUMMARY = "the card names a stage the board never routes to"
SUGGESTION = "name the stage the refiner should shape it into"
#: docs/03 keeps transcripts as pointers, never blobs, so the row carries a path.
POINTERS = {"transcript": "/tmp/kaban-attempt-1.log"}


def _ready_card(call, title: str) -> str:
    """A card shaped to `ready` by a human, and its key: the claim's precondition (docs/02)."""

    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    key = str(body["key"])
    for stage, reason in (("refinement", "shaped"), ("ready", "ready for a producer")):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the shape move to {stage}: {err}"
    return key


def _router(call) -> str:
    """An L2 agent, and the level docs/02's routing move needs for `refinement`."""

    code, _body, err = call(["agent", "add", "router", "--project", "kaban", "--level", "2"])
    assert code == 0, f"the board refused the agent: {err}"
    return "router"


def _claimed(call, key: str, actor: str) -> str:
    """The producer's lease: `attempt claim` answers the row the debrief will close."""

    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim: {err}"
    return str(body["attempt"])


def _debriefed(call, attempt: str, cls: str, *, suggestion: str | None = None) -> dict:
    """The debrief itself: the CLI names no actor, the bearer is the producer."""

    argv = ["attempt", "debrief", attempt, "--class", cls, "--summary", SUMMARY]
    if suggestion is not None:
        argv += ["--suggestion", suggestion, "--pointers-json", json.dumps(POINTERS)]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the debrief: {err}"
    return dict(body)


def _show(call, key: str) -> dict:
    """The card as the board's read-back sees it."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the board refused the read: {err}"
    return dict(body)


def _list(call, key: str) -> dict:
    """The `card list` row for one key, from the queue a producer would scan."""

    code, rows, err = call(["card", "list", "--project", "kaban", "--limit", "50"])
    assert code == 0, f"the board refused the scan: {err}"
    found = [row for row in rows if isinstance(row, dict) and row["key"] == key]
    assert len(found) == 1, f"the queue does not carry {key} exactly once: {err}"
    return found[0]


async def _move_audit(card_ref: str) -> dict:
    """The routing's own audit row: docs/09 puts the event in the same transaction."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        rows = await feed(conn, card_id=card.id, type_in={"card.moved"})
    assert rows, "the routing moved the stage without auditing it"
    return rows[-1].payload


async def _attempt_rows(card_ref: str) -> list:
    """This card's attempt rows, newest first — the columns `get_card` renders."""

    async with readonly() as conn:
        return await history(conn, card_ref=card_ref)


async def _flags(card_ref: str) -> dict:
    """A card's flags as the service reads them: JSON columns come back parsed."""

    async with readonly() as conn:
        return (await raw(conn, card_ref=card_ref))["flags"]


async def _blocked_by(card_ref: str) -> list[str]:
    """The ids this card is blocked by: the `env` row's effect, read back."""

    async with readonly() as conn:
        links = (await raw(conn, card_ref=card_ref))["links"]
    return sorted(row["to_card"] for row in links if row["type"] == "blocked_by")


async def _project_settings() -> ProjectSettings:
    """The project's resolved settings: docs/09's deep-merge, not a test's literals."""

    async with readonly() as conn:
        return await resolve(conn, (await find_project(conn, "kaban")).id)


async def _infra_cards() -> list[str]:
    """Every open card carrying docs/02's `infra-fix` label, newest act included."""

    async with readonly() as conn:
        rows = await list_stage(conn, project_ref="kaban")
    return [row.key for row in rows if INFRA_FIX in json.loads(row.labels) and row.stage != "done"]


async def _debrief_events(card_ref: str, attempt_ref: str) -> list:
    """This attempt's debrief rows: the feed is the routing's other half."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return await feed(
            conn, card_id=card.id, attempt_id=attempt_ref, type_in={"attempt.debriefed"}
        )


async def _text(card_ref: str) -> str:
    """The agent payload, so the debrief reaches the form the next producer receives."""

    async with readonly() as conn:
        return await payload(conn, card_ref=card_ref)


async def _id(card_ref: str) -> str:
    """The id behind a key: links and events name ids, docs/03 says."""

    async with readonly() as conn:
        return (await find_card(conn, card_ref)).id


@pytest.mark.parametrize("cls", UNWALKED)
def test_every_class_lands_the_card_where_docs02_says(played, call, cls: str) -> None:
    """One row of docs/02's table per run: the walk, then the stage and the audit."""

    key = _ready_card(call, f"work that failed as {cls}")
    router = _router(call)
    attempt = _claimed(call, key, router)
    answer = _debriefed(call, attempt, cls)

    assert answer["failure_class"] == cls, "the close answered a different class than the one filed"
    assert answer["status"] == "failed", "a debrief left the attempt open"

    card = _show(call, key)
    assert card["stage"] == DOCS02_DESTINATION[cls], f"{cls} routed to the wrong stage"

    audit = asyncio.run(_move_audit(key))
    assert audit == {
        "from_stage": "in_progress",
        "to_stage": DOCS02_DESTINATION[cls],
        "reason": f"debrief routed as {cls}",
    }, "the routing's audit row does not say what it did"

    assert asyncio.run(_flags(key)) == DOCS02_FLAG.get(cls, {}), (
        f"{cls} does not carry docs/02's flag for its own row"
    )
    if cls in DOCS02_LINK:
        assert asyncio.run(_blocked_by(key)), (
            "the env row wrote no blocker: docs/02's effect is lost"
        )
    else:
        assert asyncio.run(_blocked_by(key)) == [], (
            f"{cls} wrote a link docs/02 never asked for"
        )


def test_the_board_routes_exactly_the_classes_the_doc_names(played) -> None:
    """The table the code holds is the table docs/02's lines hold, one name per class."""

    assert set(ROUTING_STAGE) == FAILURE_CLASSES, (
        "a class docs/04 names has no stage in the code, or the code routes a class the doc"
        " never names — either way the board cannot say what it did"
    )
    assert ROUTING_STAGE == DOCS02_DESTINATION, "the code's routing table and docs/02 disagree"


def test_env_reuses_one_infra_fix_card_for_two_failures(played, call) -> None:
    """docs/02's `env` row, in full: the card, its settings, and the `blocked_by` it owes."""

    first = _ready_card(call, "the runner wrapper needs a sandbox")
    second = _ready_card(call, "the runner wrapper needs a sandbox too")
    router = _router(call)
    for key in (first, second):
        attempt = _claimed(call, key, router)
        _debriefed(call, attempt, "env")

    infra_keys = asyncio.run(_infra_cards())
    assert len(infra_keys) == 1, (
        "two env failures wrote two infra-fix cards: docs/02 reuses the open one"
    )

    settings = asyncio.run(_project_settings())
    card = _show(call, infra_keys[0])
    assert card["title"] == settings.guidance.infra_fix_title, (
        "the infra card carries a title the settings do not name"
    )
    assert card["labels"] == [INFRA_FIX], "the reuse reads the label, so the label must land"
    assert card["stage"] == "ready", "the infra card is not where a pick can read it"
    assert card["min_level"] == settings.escalation.infra_fix_min_level, (
        "the infra card carries a level the settings do not name"
    )
    assert _list(call, infra_keys[0])["stage"] == "ready", "the queue scan agrees with the read"

    for key in (first, second):
        assert asyncio.run(_blocked_by(key)) == [asyncio.run(_id(infra_keys[0]))], (
            f"{key} was not blocked by the infra card exactly once"
        )


def test_access_parks_ready_and_raises_needs_human(played, call) -> None:
    """docs/02's "`ready` + `needs_human`" cell, in both of its halves."""

    key = _ready_card(call, "the work needs a credential this board cannot hold")
    router = _router(call)
    attempt = _claimed(call, key, router)
    _debriefed(call, attempt, "access")

    assert _show(call, key)["stage"] == DOCS02_DESTINATION["access"], "access parked elsewhere"
    assert asyncio.run(_flags(key)) == ACCESS_FLAG, "the class lost the half of its own cell"


def test_the_debrief_lands_on_the_attempt_row_not_only_in_the_feed(played, call) -> None:
    """The row is the fact, the event is the copy: docs/09, and the reason `get_card` reads.

    `get_card` renders previous attempts from columns, so a debrief that exists only as
    an event row is lost by the next query that wants debriefs — and the payload text is
    that next query, so it is read back too.
    """

    key = _ready_card(call, "work that failed for a reason worth keeping")
    router = _router(call)
    attempt = _claimed(call, key, router)
    _debriefed(call, attempt, "other", suggestion=SUGGESTION)

    row = asyncio.run(_attempt_rows(key))[0]
    assert row.failure_class == "other", "the row carries no class"
    assert row.summary == SUMMARY, "the row carries no summary"
    assert row.suggestion == SUGGESTION, "the row carries no suggestion"
    assert row.pointers == json.dumps(POINTERS), "the row lost the transcript pointer"
    assert row.status == "failed" and row.outcome == "failure", "the row is not a closed failure"

    events = asyncio.run(_debrief_events(key, attempt))
    assert len(events) == 1, "one debrief, one audit row"
    assert set(events[0].payload) == {"failure_class", "summary", "auto"}, (
        "the feed copy is not the shape docs/09 registered for this type"
    )
    assert events[0].payload["auto"] is False, (
        "a debrief this session filed is not the auto-debrief docs/02's timeout row names"
    )
    assert "suggestion" not in events[0].payload, "the feed copy restates a column it cannot act on"

    text = asyncio.run(_text(key))
    assert "PREVIOUS ATTEMPTS (latest first):" in text, "the payload never offers the debrief"
    assert f"[failure/other] {SUMMARY}" in text, "the payload renders it from other facts"
    assert f"transcript: {POINTERS['transcript']}" in text, "the pointer is lost in the rendering"
