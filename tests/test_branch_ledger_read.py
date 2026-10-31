"""KBN-41: the branch ledger has a read, and it answers with the rows the gate judges.

docs/09 is blunt about what the server is not: no clones, no git subprocesses, no
probing a repository. A branch is `open`, `pushed`, `merged` or `abandoned` here only
because some actor reported it so, and the `done` gate then judges that ledger
(docs/02-rules). Until this card, nothing read those rows back through a door: an
actor could write them (`link_branch`, `report_branch_state`) and the gate could read
them, but the caller in the middle had no verb that answered what the gate believes —
so the only way to find out was to attempt the close and take the refusal. A client
with no database door (docs/09: clients get verbs) was flying blind on the one fact
that decides whether its work counts.

One read per door, both going through `gitops.service.ledger` — the same service call
the REST door already uses and the same rows the gate sits on, so agreement is
structural, not a promise:

* **both doors answer the same rows** — MCP `get_branch` and `kabanai branch show` are
  compared against each other, not against a hand-written expectation, and a card
  carrying a **stacked** branch (docs/07: the second branch's base is the card's own
  branch) answers every row, in branch-name order, none cut;
* **an empty ledger is a true answer, an unknown key is not** — a card that never
  linked a branch answers `[]`/`{"branches": []}` on both doors, while a key no card
  answers is refused `UNKNOWN_CARD` with the key in `details`. The two answers cannot
  be collapsed into one: the empty list already says "this card has no branches", so it
  must not also be able to say "this card does not exist" (docs/06-conventions);
* **the read and the gate judge one row** — a walk where `get_branch` says `open`, the
  close is refused with that same recorded state, a report flips the row, the read
  flips with it, and the same close then succeeds. The refusal's `details.recorded` is
  compared to the read's own entries, which is the acceptance item stated as data.

Nothing here probes a repository, and nothing writes a table: the walk's writes are the
verbs that already existed (`link_branch`, `report_branch_state`), and the read is a
read.

A test that drives the CLI stays synchronous — the CLI runs its own event loop, so the
wire work is reached through `asyncio.run` around a helper (tests/test_mcp_tools.py).
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The entry docs/06's `get_branch` row names. `state`, not `status`: the docs and the
#: doors speak of a branch's state; `card_branches.status` is that column's spelling.
ENTRY = {"branch", "base", "state", "head_sha", "reported_at"}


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


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str) -> str:
    """One more card in `kaban`, created the way a human creates one: the CLI."""

    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def test_both_doors_answer_every_row_the_ledger_records(played, call) -> None:
    """link + report over the door, then the same rows back through both doors.

    The branches are written first and read back second — the card's own walk shape —
    and the second one is **stacked**: its base is the card's primary branch, the case
    docs/07 gives and the case a read could easily lose by answering only the
    `cards.branch` pointer. Both doors are then compared to each other: a door that
    reimplemented the query would drift, and comparing each to a literal written here
    would not notice.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "ledger-reader", 1)
    primary = "kaban/KBN-1-ledger-read"
    stacked = "kaban/KBN-1-second-step"

    assert _call(
        worker, "link_branch", {"card_key": "KBN-1", "branch": primary, "base": "main"}
    )["status"] == "open", (
        "the ledger did not learn where this card is worked"
    )
    assert _call(
        worker,
        "report_branch_state",
        {"card_key": "KBN-1", "branch": primary, "state": "pushed", "head_sha": "ab12" * 10},
    )["status"] == "pushed", (
        "the ledger did not take the reported push"
    )
    assert _call(
        worker,
        "link_branch",
        {"card_key": "KBN-1", "branch": stacked, "base": primary},
    )["status"] == "open", (
        "the ledger refused the stacked branch docs/07 allows"
    )

    door = _call(worker, "get_branch", {"card_key": "KBN-1"})
    rows = door["branches"]
    assert [row["branch"] for row in rows] == sorted([primary, stacked]), (
        f"the read cut or reordered the ledger: {rows}"
    )
    for row in rows:
        assert set(row) == ENTRY, f"a row answered something other than docs/06's fields: {row}"
    by_name = {row["branch"]: row for row in rows}
    assert by_name[primary]["state"] == "pushed", "the reported state did not survive the read"
    assert by_name[primary]["head_sha"] == "ab12" * 10, "the reported head_sha is not on the row"
    assert by_name[primary]["base"] == "main", "the default base the ledger stored went missing"
    assert by_name[stacked]["base"] == primary, (
        "the stacked branch lost the base that makes it stacked (docs/07)"
    )
    assert by_name[stacked]["state"] == "open", (
        "a branch nobody reported yet reads as anything other than linked-and-open"
    )
    assert by_name[primary]["reported_at"], "a reported row answered no report timestamp"

    code, terminal, err = call(["branch", "show", "KBN-1"])
    assert code == 0, f"the terminal refused its own read: {err}"
    assert terminal == rows, (
        "the two doors do not answer the same rows, so they are not one read path: "
        f"mcp={rows} cli={terminal}"
    )
    assert _call(human, "get_branch", {"card_key": "KBN-1"})["branches"] == rows, (
        "the read depends on which bearer asks"
    )


def test_a_card_that_linked_no_branch_answers_the_empty_list(played, call) -> None:
    """The empty answer is a fact about the card, and both doors give it.

    A card that never linked a branch is the ordinary case for a card still in
    `backlog`, and docs/06's row says so out loud: the empty list is a true fact, not a
    missing implementation. The card used here is a second card in the same project as
    a card that *does* carry a branch, so an empty list cannot be the read failing to
    find the rows it should have found.
    """

    worker = _agent(call, "ledger-empty", 1)
    bare = _card(call, "a card whose branch nobody has linked yet")
    linked = "kaban/KBN-1-branch-carrier"
    assert _call(
        worker, "link_branch", {"card_key": "KBN-1", "branch": linked, "base": "main"}
    )["status"] == "open"

    assert _call(worker, "get_branch", {"card_key": bare}) == {"branches": []}, (
        "the door answered something other than the empty ledger this card has"
    )
    code, terminal, err = call(["branch", "show", bare])
    assert code == 0, f"the terminal refused the empty ledger instead of answering it: {err}"
    assert terminal == [], "the verb invented a row for a card that linked no branch"

    sibling = _call(worker, "get_branch", {"card_key": "KBN-1"})["branches"]
    assert [row["branch"] for row in sibling] == [linked], (
        "the sibling card lost its own row, so the empty answer above proves nothing"
    )


def test_a_key_no_card_answers_refuses_naming_the_key(played, call, refusal_code) -> None:
    """`UNKNOWN_CARD`, with the key in `details` — never the empty answer.

    This is the refusal half of docs/06's row, and it is the half a careless read would
    get wrong by returning `[]`: an actor that mistyped a key would read "this card has
    no branches", report against a branch that belongs to nothing, and take the close
    refusal as a mystery. Both doors refuse, and both name the key the caller wrote.
    """

    worker = _agent(call, "ledger-refuser", 1)
    ghost = "KBN-404"

    door = _call(worker, "get_branch", {"card_key": ghost})
    assert door.get("error", {}).get("code") == "UNKNOWN_CARD", (
        f"an unknown key was not refused by name: {door}"
    )
    assert door["error"]["details"] == {"card": ghost}, (
        f"the refusal did not name the key its caller wrote: {door['error']}"
    )
    assert "branches" not in door, (
        f"the door answered the empty ledger for a key that has no card: {door}"
    )
    assert ghost in door["error"]["message"], "the refusal message hid the key it refused"

    code, body, err = call(["branch", "show", ghost])
    assert code == 1, f"the terminal exited clean on a key no card answers: {body}"
    assert refusal_code(err) == "UNKNOWN_CARD", f"the terminal refused with another code: {err}"
    refused = json.loads(err)["error"]
    assert refused["details"] == {"card": ghost}, f"the terminal hid the key: {refused}"
    assert body == {}, "the terminal printed an empty answer for a key no card answers"


def test_the_read_and_the_done_gate_judge_the_same_rows(played, call, refusal_code) -> None:
    """The close the read says will fail does fail, with that same recorded state.

    The card is walked for real — claimed through the door, branch linked and reported
    `pushed`, attempt closed honestly, review taken by a different actor — and then the
    close is attempted at the state the read reports. The refusal's `details.recorded`
    is compared to the entries the read answered, entry by entry: the gate and the read
    are shown to be looking at one row, which is exactly what an actor needs before it
    reports a merge it did not make or attempts a close it will not get. Then a report
    flips that row, the read flips with it, and the same close succeeds — the whole
    gate is driven by reported state, never by a repository.
    """

    human = str(played["tokens"]["kaban"])
    worker = _agent(call, "ledger-gate", 1)
    _to_ready(call, "KBN-1")
    lease = _call(worker, "claim_task", {"card_key": "KBN-1"})
    assert lease.get("stage") == "in_progress", f"the card could not be claimed: {lease}"

    branch = "kaban/KBN-1-gate-walk"
    assert _call(
        worker, "link_branch", {"card_key": "KBN-1", "branch": branch, "base": "main"}
    )["status"] == "open"
    assert _call(
        worker,
        "report_branch_state",
        {"card_key": "KBN-1", "branch": branch, "state": "pushed", "head_sha": "be0f" * 10},
    )["status"] == "pushed"

    assert _call(
        worker, "complete_attempt", {"attempt_id": lease["attempt"], "outcome": "success"}
    )["status"] == "completed"
    assert _call(
        worker,
        "move_stage",
        {"card_key": "KBN-1", "to": "review_queue", "reason": "the walk's report is in"},
    )["stage"] == "review_queue"
    # The state machine has one road into `done`, and the reviewer is not the producer
    # (docs/02), so the human takes the review step through the CLI.
    code, _body, err = call(
        [
            "card",
            "move",
            "KBN-1",
            "--to",
            "in_review",
            "--actor",
            "nadia",
            "--reason",
            "a different actor takes the review",
        ]
    )
    assert code == 0, f"the review step refused the card: {err}"

    seen = _call(human, "get_branch", {"card_key": "KBN-1"})["branches"]
    assert [(row["branch"], row["state"]) for row in seen] == [(branch, "pushed")], (
        f"the read did not report the state the gate is about to judge: {seen}"
    )
    assert _call(worker, "get_branch", {"card_key": "KBN-1"})["branches"] == seen, (
        "the producer and the reviewer do not see one ledger, so the gate cannot judge both"
    )

    code, _body, err = call(
        ["card", "move", "KBN-1", "--to", "done", "--actor", "nadia", "--reason", "close the walk"]
    )
    assert code == 1, "the gate let a card reach done on a branch nobody reported merged"
    assert refusal_code(err) == "ILLEGAL_MOVE", f"the gate refused with another code: {err}"
    gate = json.loads(err)["error"]
    assert gate["details"]["card_branch"] == branch, (
        f"the gate did not name the branch its own pointer carries: {gate}"
    )
    assert gate["details"]["recorded"] == [
        {"branch": row["branch"], "status": row["state"]} for row in seen
    ], (
        "the gate and the read are not judging the same rows: "
        f"gate={gate['details']['recorded']} read={seen}"
    )

    assert _call(
        worker,
        "report_branch_state",
        {"card_key": "KBN-1", "branch": branch, "state": "merged", "head_sha": "cafe" * 10},
    )["status"] == "merged"
    after = _call(worker, "get_branch", {"card_key": "KBN-1"})["branches"]
    assert [(row["branch"], row["state"]) for row in after] == [(branch, "merged")], (
        f"the read did not follow the report the gate reads: {after}"
    )

    code, _body, err = call(
        [
            "card",
            "move",
            "KBN-1",
            "--to",
            "done",
            "--actor",
            "nadia",
            "--reason",
            "the ledger says merged",
        ]
    )
    assert code == 0, f"the gate refused a close its own ledger now supports: {err}"
    assert _call(worker, "get_branch", {"card_key": "KBN-1"})["branches"] == after, (
        "the close behind the gate wrote the ledger, so the read is not a read of it"
    )
