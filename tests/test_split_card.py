"""KBN-75: the coarse card becomes its siblings through the tool, and back
through the board's own reads.

`split_card` left the declared-boundary list with this card (the KBN-73
`record_review` and KBN-74 `create_subtask` moves are the pattern): the tool
answers with the parent's body and its children, and the rules are
`cards.service.split`'s — the door holds none. One test group per acceptance
item, every walk end to end through the wire and back through the board's own
reads:

* **siblings-in-one-transaction** — a split creates every child and marks the
  parent in one transaction: the children answer keys in the parent's project
  at the stage the `create_subtask` inheritance names (a `refinement` parent
  shapes a `ready` child), each carries a `split_from` link naming the parent,
  the feed holds the `card.created`, `card.linked` and `card.moved` rows
  together — one transaction committed as one — and a refused child costs the
  parent nothing: the caps apply per child exactly as any create answers, the
  over-cap child refuses the **whole** split (the reading KBN-75 records: the
  alternative would leave a parent split in half by a cap nobody chose), writes
  no row, consumes no card number, and the next split takes the number the
  refused one did not earn (the KBN-48 rule, now on the new door);
* **children-are-one-session-sized** — every child carries its own acceptance
  items and verification commands, and the gates read them from the child, not
  the parent: `INCOMPLETE_VERIFICATION` names the child's declared commands
  when the report covers only the parent's, the `review_queue` move passes on
  the child's own ok verdicts and refuses on the child's own failed ones;
* **both-keep-modes** — `keep=none` marks the parent `done` with its links
  (the split's own act: the `done` ledger gate does not judge it, and the
  parent's own attempt and ledger rows stay exactly as they were — 07: a ledger
  row is not rewritten after the fact), and `keep=summary` keeps it in the
  stage it was in and rewrites its description to a pointer set naming the
  siblings, `canonical_hash` recomputed the way `update` recomputes it;
* **the-boundary-is-gone** — the tool answers cards, not `NOT_IMPLEMENTED`: an
  unknown parent is named `UNKNOWN_CARD` (the names a boundary never read are
  resolved now), an L1 caller is refused `LEVEL_REQUIRED` by the board's own
  check — the example the boundary carried moved here — the door and the
  service refuse with the same body, and the schema still declares the row's
  three arguments;
* the recorded readings — the stage rule (only `refinement` and `in_progress`
  parents split, any other stage answers `ILLEGAL_MOVE` naming the legal
  pair), the actor rule (the 02 ownership guard bites from `in_progress`: the
  live lease holder, or the last attempt's actor when no lease is live, and a
  human is any other actor too), the child shape (required keys, outer kinds,
  `bool` refused as a priority by name, the empty ask, and the badly shaped
  list item answering the same body the terminal's `card add` answers), and
  the child stages from an `in_progress` parent (the `create_subtask`
  inheritance: a `refinement` child, where its own shaping pass happens).

The caps come from the settings model (`ProjectSettings()`), the pattern
tests/test_budget_caps.py names: a test that hard-coded 80 would report a
cap these tests could not reproduce. The CLI walk stays synchronous and
reaches the wire through `asyncio.run` around a helper (tests/test_mcp_tools.py
the pattern).
"""

import asyncio
import hashlib
import json
from datetime import timedelta

import httpx2
from kabanai.core import dtime
from kabanai.core.config import ProjectSettings, resolve_system_settings
from kabanai.core.db import transaction
from kabanai.core.errors import Rejected, refusal
from kabanai.core.limits import FALLBACK_CHARS_PER_TOKEN
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.cards.service import CHILD_KINDS, split
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The defaults every board starts from — the caps the refusals quote.
CAPS = ProjectSettings()

#: The three commands test 3 walks with: the parent declares one, each child
#: declares its own, and the gates are asked which column they read. None is
#: ever run — a card's `verification` column is the review anchor, and the
#: reports below name them as stored text.
PARENT_CMD = "uv run pytest tests/parent-only -q"
CHILD_A_CMD = "uv run pytest tests/child-a -q"
CHILD_B_CMD = "uv run ruff check backend"


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One tool call over the wire, through a door of its own: the body it answered."""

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


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _refiner(call) -> str:
    """The L2 token the row's level gate lets through: splitting is refinement."""

    return _agent(call, "refiner", CAPS.stage.refinement)


def _move(call, key: str, to: str) -> None:
    """One human stage move, the way the fixture walks move cards."""

    code, _body, err = call(
        ["card", "move", key, "--to", to, "--actor", "llipox", "--reason", "the walk needs it"]
    )
    assert code == 0, f"the board refused a legal move: {err}"


def _rows(call) -> list:
    """This project's cards, through the board's own read."""

    code, body, err = call(["card", "list", "--project", "kaban"])
    assert code == 0, f"the board refused its own card list: {err}"
    return list(body)


def _feed(call) -> list:
    """This project's feed, through the board's own read."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    return list(rows)


def _next_key(rows: list) -> str:
    """The key the next accepted create of this project owes (docs/03 numbering)."""

    highest = max(int(str(row["key"]).rsplit("-", 1)[1]) for row in rows)
    return f"KBN-{highest + 1}"


def _raw(token: str, key: str) -> dict:
    """The exact row, JSON columns parsed — the door's `get_card_raw`, uncapped."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


def _child(title: str = "a sibling the refiner shaped", **columns: object) -> dict:
    """One child object of the shape docs/06's row now types."""

    child: dict = {
        "title_en": title,
        "description_en": "prose the docs/06 row types, within every cap",
        "acceptance": [{"id": "a1", "text": "it renders", "verify": "test"}],
        "verification": [{"cmd": CHILD_A_CMD}],
        "priority": 2,
        "domain": "code",
    }
    child.update(columns)
    return child


def _split(token: str, parent: str, children: list, keep: str = "none") -> dict:
    """One `split_card` call over the wire with the row's typed arguments."""

    return _call(
        token,
        "split_card",
        {"card_key": parent, "children": children, "keep": keep},
    )


def _service_split(parent: str, actor_name: str, children: list, keep: str) -> dict:
    """The body `cards.service.split` answers, rendered by the board's own
    renderer — the comparison that says the gate is the service's."""

    async def run() -> dict:
        async with transaction() as conn:
            who = (await actor_of(conn, actor_name)).id
            try:
                await split(
                    conn,
                    card_ref=parent,
                    actor_id=who,
                    children=children,
                    keep=keep,
                )
            except Rejected as exc:
                return dict(refusal(exc)["error"])
            raise AssertionError(f"the service split {parent}")

    return asyncio.run(run())


def test_the_split_creates_every_sibling_and_marks_the_parent(played, call) -> None:
    """`siblings-in-one-transaction`: every child, the parent's marking, one commit.

    The parent stands in `refinement`, so the `create_subtask` inheritance the
    service records shapes `ready` children. Each child carries a `split_from`
    link naming the parent, reads back with its own acceptance items and
    verification commands, and the feed holds the `card.created`, `card.linked`
    and `card.moved` rows of the one transaction together — a split that had
    refused anywhere would have committed none of them. The answer is the
    parent's body and its children: the `NOT_IMPLEMENTED` the boundary gave is
    spent.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _move(call, "KBN-1", "refinement")
    refiner = _refiner(call)
    owed = _next_key(_rows(call))
    owed_two = f"KBN-{int(owed.rsplit('-', 1)[1]) + 1}"

    answer = _split(
        refiner,
        "KBN-1",
        [
            _child("the first sibling"),
            _child("the second sibling", priority=1),
        ],
        keep="none",
    )
    assert "error" not in answer, f"the built tool still answers a refusal: {answer}"
    assert answer == {
        "key": "KBN-1",
        "stage": "done",
        "children": [
            {"key": owed, "stage": "ready"},
            {"key": owed_two, "stage": "ready"},
        ],
    }, f"the split is not the row's answer: {answer}"

    parent = _raw(tokens["kaban"], "KBN-1")
    assert parent["stage"] == "done", parent["stage"]
    child_rows = []
    for entry in answer["children"]:
        child = _raw(refiner, entry["key"])
        child_rows.append(child)
        assert child["stage"] == "ready", child["stage"]
        assert child["project_id"] == parent["project_id"], "the child left the parent's project"
        assert {"from_card": child["id"], "to_card": parent["id"], "type": "split_from"} in (
            child["links"]
        ), f"{entry['key']} carries no split_from link naming the parent: {child['links']}"

    feed = _feed(call)
    child_ids = {row["id"] for row in child_rows}
    created = [row for row in feed if row["type"] == "card.created" and row["card_id"] in child_ids]
    assert len(created) == 2 and {row["payload"]["key"] for row in created} == {
        owed,
        owed_two,
    }, "the feed does not hold both `card.created` rows"
    linked = [
        row
        for row in feed
        if row["type"] == "card.linked"
        and row["card_id"] in child_ids
        and row["payload"].get("type") == "split_from"
    ]
    assert len(linked) == 2, "the feed does not hold both `split_from` link rows"
    moved = [
        row
        for row in feed
        if row["type"] == "card.moved"
        and row["card_id"] == parent["id"]
        and row["payload"]["to_stage"] == "done"
    ]
    assert len(moved) == 1, "the parent's marking is not one `card.moved` row"
    assert moved[0]["payload"]["to_stage"] == "done", moved[0]["payload"]
    assert owed in moved[0]["payload"]["reason"] and owed_two in moved[0]["payload"]["reason"], (
        f"the marking does not say what happened: {moved[0]['payload']['reason']}"
    )
    assert owed in [row["key"] for row in _rows(call)], "the child is not in the project's list"


def test_a_refused_child_costs_the_parent_nothing_and_consumes_no_number(played, call) -> None:
    """`siblings-in-one-transaction`, the caps reading: one transaction, all or nothing.

    Each child is measured on its own — the title, the description and the
    rendered payload exactly as any create measures — and a child over any cap
    refuses the **whole** split: the first child of the ask is minted and then
    rolled back with the refusal, the parent keeps its stage and its
    `updated_at`, no row reaches the feed, and the accepted split after them
    takes the number the refused ones did not earn (KBN-48's rule, the reading
    KBN-75 records: creating the children that fit and refusing the rest would
    leave a parent split in half by a cap nobody chose).
    """

    refiner = _refiner(call)
    _move(call, "KBN-1", "refinement")
    before_rows, before_feed = _rows(call), _feed(call)
    parent_before = _raw(refiner, "KBN-1")
    owed = _next_key(before_rows)

    too_wide = "x" * (CAPS.limits.card_payload_tokens * FALLBACK_CHARS_PER_TOKEN + 1)
    wide_payload = _door_error(
        _split(
            refiner,
            "KBN-1",
            [
                _child(),
                _child(
                    "the sibling too wide to read",
                    acceptance=[{"id": "a1", "text": too_wide}],
                ),
            ],
        )
    )
    assert wide_payload["code"] == "BUDGET", wide_payload
    assert wide_payload["details"]["subject"] == "card.payload", wide_payload
    assert wide_payload["details"]["cap"] == CAPS.limits.card_payload_tokens, wide_payload
    assert wide_payload["details"]["measured"] > CAPS.limits.card_payload_tokens, wide_payload

    wide_title = _door_error(
        _split(
            refiner,
            "KBN-1",
            [_child(), _child("x" * (CAPS.limits.title_chars + 1))],
        )
    )
    assert wide_title["code"] == "BUDGET", wide_title
    assert wide_title["details"]["subject"] == "card.title", wide_title
    assert wide_title["details"]["cap"] == CAPS.limits.title_chars, wide_title

    assert _rows(call) == before_rows, "a refused child wrote a row"
    assert _feed(call) == before_feed, "a refused child reached the feed"
    parent_after = _raw(refiner, "KBN-1")
    assert parent_after["stage"] == "refinement", "the refusal moved the parent anyway"
    assert parent_after["updated_at"] == parent_before["updated_at"], (
        "the refusal touched the parent it refused to split"
    )

    answer = _split(refiner, "KBN-1", [_child()], keep="none")
    assert "error" not in answer, f"the accepted split was refused too: {answer}"
    assert answer["children"][0]["key"] == owed, (
        f"a refused child consumed the number: the next card got {answer['children'][0]['key']}, "
        f"not the {owed} it was owed"
    )


def test_the_gates_read_the_child_not_the_parent(played, call) -> None:
    """`children-are-one-session-sized`: the child's own commands are the gate's.

    The parent declares a command of its own, and each child declares another:
    the close of a child's attempt that covers only the **parent's** command is
    refused `INCOMPLETE_VERIFICATION` naming the child's — the report gate read
    the child's column, not the parent's — the same attempt then closes with
    the child's command reported ok and moves to `review_queue` on its own
    verdicts, while a sibling that closes honestly failed is refused the move
    by its own commands. None of it touches the parent, which stands `done`
    through the whole walk.
    """

    _move(call, "KBN-1", "refinement")
    code, _body, err = call(
        ["card", "update", "KBN-1", "--actor", "llipox", "--verification", PARENT_CMD]
    )
    assert code == 0, f"the board refused to shape the parent: {err}"
    refiner = _refiner(call)

    answer = _split(
        refiner,
        "KBN-1",
        [
            _child("the first sibling", verification=[{"cmd": CHILD_A_CMD}]),
            _child("the second sibling", verification=[{"cmd": CHILD_B_CMD}]),
        ],
    )
    assert "error" not in answer, answer
    first, second = (entry["key"] for entry in answer["children"])

    read_back = _raw(refiner, first)
    assert read_back["acceptance"] == [{"id": "a1", "text": "it renders", "verify": "test"}]
    assert read_back["verification"] == [{"cmd": CHILD_A_CMD}]
    sibling = _raw(refiner, second)
    assert sibling["verification"] == [{"cmd": CHILD_B_CMD}]

    claimer = _agent(call, "claimer", 1)
    claimed = _call(claimer, "claim_task", {"card_key": first})
    assert "error" not in claimed, f"the child was not claimable: {claimed}"
    attempt = str(claimed["attempt"])

    covering_only_the_parent = _door_error(
        _call(
            claimer,
            "complete_attempt",
            {
                "attempt_id": attempt,
                "outcome": "success",
                "verification_results": [
                    {"cmd": PARENT_CMD, "ok": True, "output_ref": "tmp/KBN-75/parent.log"}
                ],
            },
        )
    )
    assert covering_only_the_parent["code"] == "INCOMPLETE_VERIFICATION", (
        covering_only_the_parent
    )
    assert covering_only_the_parent["details"] == {
        "missing": [CHILD_A_CMD],
        "declared": [CHILD_A_CMD],
    }, (
        "the report gate did not read the child's declared set — the parent's "
        f"command satisfied it: {covering_only_the_parent}"
    )

    closed = _call(
        claimer,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": [
                {"cmd": CHILD_A_CMD, "ok": True, "output_ref": "tmp/KBN-75/child-a.log"}
            ],
        },
    )
    assert closed["status"] == "completed", closed
    moved = _call(
        claimer,
        "move_stage",
        {"card_key": first, "to": "review_queue", "reason": "the child's commands passed"},
    )
    assert moved["stage"] == "review_queue", f"the child's own ok verdicts did not move it: {moved}"

    claimer_b = _agent(call, "claimer-b", 1)
    claimed_b = _call(claimer_b, "claim_task", {"card_key": second})
    assert "error" not in claimed_b, claimed_b
    closed_b = _call(
        claimer_b,
        "complete_attempt",
        {
            "attempt_id": str(claimed_b["attempt"]),
            "outcome": "success",
            "verification_results": [
                {"cmd": CHILD_B_CMD, "ok": False, "output_ref": "tmp/KBN-75/child-b.log"}
            ],
        },
    )
    assert closed_b["status"] == "completed", (
        f"an honestly failed report should close: {closed_b}"
    )
    refused_move = _door_error(
        _call(
            claimer_b,
            "move_stage",
            {"card_key": second, "to": "review_queue", "reason": "the sibling's commands failed"},
        )
    )
    assert refused_move["code"] == "ILLEGAL_MOVE", refused_move
    assert refused_move["details"] == {"declared": [CHILD_B_CMD], "not_ok": [CHILD_B_CMD]}, (
        f"the move gate did not read the sibling's own commands: {refused_move}"
    )

    parent = _raw(refiner, "KBN-1")
    assert parent["stage"] == "done", "the parent was part of the child's walk"


def test_keep_summary_keeps_the_parent_as_a_summary_card(played, call) -> None:
    """`both-keep-modes`: the summary card keeps its stage and becomes its text.

    `keep=none`'s marking is walked in the minting test above. This one walks
    the other mode: the parent stays in the stage it was in ("keeps" read
    literally), its title stays what it was, its `description_en` becomes a
    pointer set naming the siblings by key (docs/04 "Pointers over prose"),
    its `canonical_hash` is recomputed the way `update` recomputes it, and the
    `split_from` rows — the children's links naming the parent — are the link
    record of what it became.
    """

    _move(call, "KBN-1", "refinement")
    refiner = _refiner(call)
    before = _raw(refiner, "KBN-1")
    owed = _next_key(_rows(call))
    owed_two = f"KBN-{int(owed.rsplit('-', 1)[1]) + 1}"
    # The fixture's own shaping move already wrote one `card.moved` for the
    # parent; the summary card must not add another.
    moved_before = [
        row
        for row in _feed(call)
        if row["type"] == "card.moved" and row["card_id"] == before["id"]
    ]

    answer = _split(
        refiner,
        "KBN-1",
        [_child("the first sibling"), _child("the second sibling")],
        keep="summary",
    )
    assert "error" not in answer, answer
    assert answer["stage"] == "refinement", f"the summary card did not keep its stage: {answer}"

    parent = _raw(refiner, "KBN-1")
    assert parent["stage"] == "refinement", parent["stage"]
    assert parent["title_en"] == before["title_en"], "the summary card lost its title"
    assert parent["description_en"].startswith("Split into siblings:"), parent["description_en"]
    assert owed in parent["description_en"] and owed_two in parent["description_en"], (
        f"the summary does not name the siblings: {parent['description_en']}"
    )
    assert parent["canonical_hash"] == hashlib.sha256(
        (parent["title_en"] + parent["description_en"]).encode("utf-8")
    ).hexdigest(), "the canonical hash was not recomputed for the new text"
    assert parent["links"] == [], (
        f"the parent carries links of its own: {parent['links']} — the split_from "
        "rows are the children's"
    )
    for entry in answer["children"]:
        child = _raw(refiner, entry["key"])
        assert {"from_card": child["id"], "to_card": parent["id"], "type": "split_from"} in (
            child["links"]
        ), f"{entry['key']} lost its split_from link: {child['links']}"

    feed = _feed(call)
    updated = [
        row for row in feed if row["type"] == "card.updated" and row["card_id"] == parent["id"]
    ]
    assert len(updated) == 1, "the summary rewrite is not one `card.updated` row"
    assert "description_en" in updated[0]["payload"]["fields"], updated[0]["payload"]
    moved_after = [
        row
        for row in feed
        if row["type"] == "card.moved" and row["card_id"] == parent["id"]
    ]
    assert len(moved_after) == len(moved_before), "the summary card moved"


def test_the_split_touches_no_attempt_row_and_no_ledger_row(played, call) -> None:
    """The card's recorded answer: the split neither fabricates nor rewrites history.

    The parent was claimed by its own actor and reported `merged` on its own
    branch — the attempt row and the ledger row are that actor's own acts. The
    split (filed by the lease holder, which the ownership guard allows) marks
    the parent `done` without consulting the ledger gate and without writing an
    attempt row or a ledger row: 07 says a ledger row is not rewritten after the
    fact, so every existing row stays exactly as the record of what was
    believed, and the `done` marking is the split's own act.
    """

    _move(call, "KBN-1", "refinement")
    _move(call, "KBN-1", "ready")
    worker = _agent(call, "worker", CAPS.stage.refinement)
    claimed = _call(worker, "claim_task", {"card_key": "KBN-1"})
    assert "error" not in claimed and claimed["stage"] == "in_progress", claimed
    linked = _call(
        worker,
        "link_branch",
        {"card_key": "KBN-1", "branch": "kaban/KBN-1-parent", "base": "main"},
    )
    assert "error" not in linked, linked
    reported = _call(
        worker,
        "report_branch_state",
        {
            "card_key": "KBN-1",
            "branch": "kaban/KBN-1-parent",
            "state": "merged",
            "head_sha": "0123456789abcdef0123456789abcdef01234567",
        },
    )
    assert "error" not in reported, reported

    before_attempts = _call(worker, "get_attempts", {"card_key": "KBN-1"})
    before_ledger = _call(worker, "get_branch", {"card_key": "KBN-1"})
    assert before_attempts["attempts"][0]["status"] == "leased", "the fixture attempt is not live"
    assert before_ledger["branches"][0]["state"] == "merged", before_ledger

    answer = _split(worker, "KBN-1", [_child()], keep="none")
    assert "error" not in answer, answer
    assert answer["stage"] == "done", answer
    assert answer["children"][0]["stage"] == "refinement", (
        "an in_progress parent did not shape a refinement child (KBN-74's inheritance)"
    )

    after_attempts = _call(worker, "get_attempts", {"card_key": "KBN-1"})
    after_ledger = _call(worker, "get_branch", {"card_key": "KBN-1"})
    assert after_attempts == before_attempts, (
        f"the split touched the parent's attempt row: {after_attempts}"
    )
    assert after_ledger == before_ledger, f"the split rewrote the ledger: {after_ledger}"
    parent = _raw(worker, "KBN-1")
    assert parent["stage"] == "done", parent["stage"]


def test_only_refinement_and_in_progress_parents_split(played, call) -> None:
    """The stage rule the card's description answers: `in_progress`/`refinement`.

    docs/06's row stated the effect and named no stage; this is the reading
    KBN-75 records — a split is allowed from `refinement`, the stage 02 names
    for decomposing, and from `in_progress`, where a worker discovers the card
    is too coarse — and any other stage answers `ILLEGAL_MOVE` naming the legal
    pair, writing nothing.
    """

    refiner = _refiner(call)
    before_rows, before_feed = _rows(call), _feed(call)

    from_backlog = _door_error(_split(refiner, "KBN-1", [_child()]))
    assert from_backlog["code"] == "ILLEGAL_MOVE", from_backlog
    assert from_backlog["legal"] == ["in_progress", "refinement"], from_backlog
    assert "backlog" in from_backlog["message"], from_backlog["message"]
    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"

    _move(call, "KBN-1", "refinement")
    _move(call, "KBN-1", "ready")
    shaped = _rows(call), _feed(call)
    from_ready = _door_error(_split(refiner, "KBN-1", [_child()]))
    assert from_ready["code"] == "ILLEGAL_MOVE", from_ready
    assert "ready" in from_ready["message"], from_ready["message"]
    assert (_rows(call), _feed(call)) == shaped, "the refusal wrote something"


def test_the_ownership_guard_bites_from_in_progress(played, call, monkeypatch) -> None:
    """The actor rule the card asked for: who may split, and why.

    docs/06's row named no actor rule; this is the reading KBN-75 records —
    from `in_progress` the 02 ownership guard bites as it does for every move
    out of that stage: the live lease holder, or the last attempt's actor when
    no lease is live, and a human is any other actor too. The level gate runs
    first (splitting is refinement work), so the walk uses an L2 holder.
    """

    monkeypatch.setenv("KABANAI_LEASE__AGENT_TTL_MIN", "1")
    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _move(call, "KBN-1", "refinement")
    _move(call, "KBN-1", "ready")
    worker = _agent(call, "worker", CAPS.stage.refinement)
    claimed = _call(worker, "claim_task", {"card_key": "KBN-1"})
    assert "error" not in claimed and claimed["stage"] == "in_progress", claimed

    bystander = _agent(call, "bystander", CAPS.stage.refinement)
    stale = _door_error(_split(bystander, "KBN-1", [_child()]))
    assert stale["code"] == "STALE_LEASE", (
        f"a bystander split a card under a live lease: {stale}"
    )
    human_stale = _door_error(_split(tokens["kaban"], "KBN-1", [_child()]))
    assert human_stale["code"] == "STALE_LEASE", (
        f"a human split a card under a live lease: {human_stale}"
    )

    # The lease dies unswept: the fallback is the last attempt's actor (02-rules).
    real = dtime.now
    monkeypatch.setattr(
        dtime,
        "now",
        lambda: real() + timedelta(minutes=CAPS.lease.agent_ttl_min + 1),
    )
    dead = _door_error(_split(bystander, "KBN-1", [_child()]))
    assert dead["code"] == "NOT_LEASE_HOLDER", f"the dead-lease fallback refused nobody: {dead}"

    answer = _split(worker, "KBN-1", [_child()], keep="none")
    assert "error" not in answer, f"the owner itself could not split: {answer}"
    assert answer["stage"] == "done", answer
    assert answer["children"][0]["stage"] == "refinement", answer


def test_the_level_gate_is_the_board_own(played, call) -> None:
    """`the-boundary-is-gone`: the L1 example moved here, and the gate is the board's.

    The boundary answered `NOT_IMPLEMENTED` before any gate; the built tool
    enforces the level gate docs/06's row declares: an L1 agent calling it is
    refused `LEVEL_REQUIRED` by the service, the door saying the same body, and
    the refusal writing nothing. An unknown parent is named `UNKNOWN_CARD` —
    the names a boundary never read are resolved now.
    """

    _move(call, "KBN-1", "refinement")
    junior = _agent(call, "junior", 1)
    before_rows, before_feed = _rows(call), _feed(call)

    children = [_child()]
    at_the_door = _door_error(_split(junior, "KBN-1", children))
    assert at_the_door["code"] == "LEVEL_REQUIRED", at_the_door
    assert at_the_door["details"] == {"required": CAPS.stage.refinement, "actual": 1}, (
        at_the_door
    )

    at_the_service = _service_split("KBN-1", "junior", children, keep="none")
    assert at_the_service == at_the_door, (
        f"the door and the service refuse with different bodies:"
        f"\n{at_the_door}\n{at_the_service}"
    )
    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"


def test_an_unknown_parent_is_named_not_guessed(played, call) -> None:
    """A built tool resolves the names a boundary never read.

    `UNKNOWN_CARD` naming the key is docs/06's answer for a key no card
    answers, and the refusal writes nothing: the split never happened.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    before_rows, before_feed = _rows(call), _feed(call)
    refused = _door_error(_split(str(tokens["kaban"]), "KBN-404", [_child()]))
    assert refused["code"] == "UNKNOWN_CARD", refused
    assert refused["details"] == {"card": "KBN-404"}, refused
    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"


async def test_the_door_still_declares_the_rows_arguments() -> None:
    """The row's three arguments are still what the client reads back as a schema.

    The tool left the boundary list, but docs/06's row declares the same
    arguments it always did: a client written against the doc still compiles
    its call against the door.
    """

    async with Client(Door().server, raise_exceptions=True) as client:
        listed = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
    assert listed["split_card"].get("required", []) == ["card_key", "children", "keep"], (
        f"split_card stopped declaring its row: {listed['split_card']}"
    )


def test_the_ask_grammar_refuses_before_the_board(played, call) -> None:
    """The child shape the row now types, read before the board (KBN-73's precedent).

    Every refusal writes nothing: the keep word, the empty ask, the missing
    required keys, the key the shape does not type, the wrong outer kind — and
    the badly shaped list item, which answers the same body the terminal's
    `card add` answers for the same ask (the KBN-48/KBN-74 parity: one
    `require_list_shape`, two doors).
    """

    refiner = _refiner(call)
    _move(call, "KBN-1", "refinement")
    before_rows, before_feed = _rows(call), _feed(call)

    bad_keep = _door_error(_split(refiner, "KBN-1", [_child()], keep="maybe"))
    assert bad_keep["code"] == "ILLEGAL_MOVE", bad_keep
    assert bad_keep["legal"] == ["none", "summary"], bad_keep

    empty = _door_error(_split(refiner, "KBN-1", []))
    assert empty["code"] == "MALFORMED_ARGUMENT", empty
    assert empty["details"]["field"] == "children", empty

    missing = _door_error(
        _split(
            refiner,
            "KBN-1",
            [{"title_en": "x", "description_en": "y", "priority": 2, "domain": "code"}],
        )
    )
    assert missing["code"] == "MALFORMED_ARGUMENT", missing
    assert missing["details"]["child"] == 0, missing
    assert missing["details"]["missing"] == ["acceptance", "verification"], missing

    unknown = _door_error(_split(refiner, "KBN-1", [{**_child(), "labels": ["x"]}], keep="none"))
    assert unknown["code"] == "MALFORMED_ARGUMENT", unknown
    assert unknown["details"]["unknown"] == ["labels"], unknown
    assert unknown["legal"] == sorted(CHILD_KINDS), unknown

    string_priority = _door_error(
        _split(refiner, "KBN-1", [{**_child(), "priority": "2"}], keep="none")
    )
    assert string_priority["code"] == "MALFORMED_ARGUMENT", string_priority
    assert string_priority["details"]["found"] == "str", string_priority

    bool_priority = _door_error(
        _split(refiner, "KBN-1", [{**_child(), "priority": True}], keep="none")
    )
    assert bool_priority["code"] == "MALFORMED_ARGUMENT", bool_priority
    assert bool_priority["details"]["found"] == "bool", bool_priority

    at_the_door = _door_error(
        _split(
            refiner,
            "KBN-1",
            [{**_child(), "acceptance": [{"id": "lonely-id"}]}],
        )
    )
    code, _body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "the same ask at the terminal",
            "--acceptance",
            "lonely-id",
        ]
    )
    assert code == 1, "the terminal stored the badly shaped item"
    at_the_terminal = dict(json.loads(err)["error"])
    assert at_the_door == at_the_terminal, (
        f"the same ask refuses differently on the two create doors:"
        f"\n{at_the_door}\n{at_the_terminal}"
    )
    assert at_the_door["details"]["field"] == "acceptance", at_the_door

    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"


def test_a_service_split_without_a_door_still_answers_one_body(played, call) -> None:
    """The rule lives in the service, so a call that skips the door meets it there.

    The same split the tool performs, performed through `cards.service.split`
    directly by a human caller — who carries no level (docs/05) and meets no
    role the row does not name: the children, the links and the marking are
    the service's answer, not the handler's (docs/09: thin transports over one
    service layer).
    """

    _move(call, "KBN-1", "refinement")

    async def run() -> dict:
        async with transaction() as conn:
            who = (await actor_of(conn, "llipox")).id
            return await split(
                conn,
                card_ref="KBN-1",
                actor_id=who,
                children=[_child("the sibling without the door")],
                keep="none",
            )

    answer = asyncio.run(run())
    assert answer["key"] == "KBN-1", answer
    assert answer["stage"] == "done", answer
    assert len(answer["children"]) == 1, answer