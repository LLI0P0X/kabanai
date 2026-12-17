"""KBN-14: a `done` blocker releases the card it blocked — and the merged
report's cleanup has since removed the dead edge (KBN-79).

docs/02 Rules derives blocking from one sentence: a card is excluded while an
unresolved `blocked_by` link exists "(link target not `done`)". The pick and the
claim both read that one decision — `blocking_open` behind `pickable`, and the
same read inside the claim's guard — so nothing about the release depends on
which door arrived. What no test carried before this file was the other half:
that the moment the blocker reaches `done` the blocked card becomes pickable and
claimable again. The board owner's question — does development stop if the
links are never removed? — is answered by this walk, not by a reading of a query.

**KBN-79 amended the row-stays half of this walk.** The owner's decision of
2026-10-29 placed the `blocked_by` cleanup at M2 ("M1 does the row only",
docs/10), and this file was written under it: the merged report marked the
ledger and the row sat untouched until an `unlink_card` asked for it. M2 has
now landed that machinery (docs/07-merging): **the merged report removes the
`blocked_by` rows that point at the merged card** — dead edges, cleaned up in
the report's own transaction. So in this walk the row is gone by the end: the
merged report removed it, not the release, and eligibility never waited on the
removal (docs/02: blocking is derived from the target's stage). The release
half — pickable and claimable once the blocker is `done` — is exactly what it
was; only the closing read-back of the row changed.

One walk proves both halves of the single decision, through the tool door in
the shape `tests/test_unlink_card.py` walks its contract:

* **while the blocker is open** — `next_task` excludes the only ready card in
  the project (the plain `NO_TASK` of an empty queue), and `claim_task` refuses
  with `ILLEGAL_MOVE` naming the blocker **by key**: message and
  `details.blocked_by` carry `KBN-2`, never the ids `card_links` stores behind
  those keys — docs/06's rule that an id in a refusal body is a fact the caller
  cannot act on, the same translation `unlink_card` made for the links it names.
  The refused claim writes no attempt row.
* **once the blocker is done** — the blocker is *walked*, not staged: claimed
  through the door, its branch linked and reported `merged` (the `done` gate
  reads that ledger, never a repository — and that report is also where the
  merged card's dead edges go, KBN-79), the attempt completed, then
  `review_queue -> in_review -> done` — review taken by a different actor than
  the producer, because the state machine has exactly one road into `done`.
  Then `next_task` offers the blocked card in the same breath it claims it, and
  the holder's re-claim answers that same lease (docs/06: the live lease back,
  not `ALREADY_CLAIMED`) — the success half opposite the refusal above. The
  closing read-backs are door calls too: `get_card_raw` lists **no** `blocked_by`
  row — the merged report removed it (KBN-79), the release did not — while
  `get_card` renders `BLOCKERS: none`, the derived view every pick reads.

`card add` is the one CLI call in the walk, and the only one the walk is
allowed: the M1 verb set is frozen at one verb per service call (docs/10), so
creating this test's second card through a door-shaped `card link` — or any
other verb this card would have to invent — is not on the menu.
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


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


def _blocker(call, title: str) -> None:
    """One more card in `kaban`, created the way a human would: the link's target."""

    code, _body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the blocker card: {err}"


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _to_ready(call, token: str, key: str) -> None:
    """The two legal moves that put a fresh card where a pick may reach it."""

    for stage in ("refinement", "ready"):
        answer = _call(
            token,
            "move_stage",
            {"card_key": key, "to": stage, "reason": f"walk-in: {key} enters the {stage} stage"},
        )
        assert "error" not in answer, f"the board refused the move into {stage}: {answer}"


def test_the_done_blocker_releases_the_card_it_blocked(played, call) -> None:
    """Both halves of one derived decision, proven by one real walk through the door.

    Nothing in this test restates the predicate: every move below is a call some
    caller could make, and every assertion is on the body that call answered or
    the row the board read back afterwards. The blocker is walked all the way to
    `done` the way any card is walked — claim, branch report, completion, review
    — because the walk *is* the release event this card exists to prove. The
    branch report in that walk is also where KBN-79's cleanup removes the dead
    edge, so the closing read-back asserts the row is **gone** — removed by the
    merged report, not by the release, and eligibility never waited on it.
    """

    human = str(played["tokens"]["kaban"])  # the project owner: reviews, but did not produce
    agent = _agent(call, "release-reader", 1)
    _blocker(call, "the blocker the board walks to done")

    # The blocked card enters the queue the only way the state machine allows: real
    # moves. The blocker stays in `backlog` until its own walk starts, so the pick
    # below has exactly one candidate to exclude — nothing can dilute the NO_TASK.
    _to_ready(call, human, "KBN-1")

    # The link is a door write, exactly as docs/06 types it: `flag_card` routes a
    # `set: {blocked_by: key}` to a link row, and the card takes no flag for it.
    assert _call(agent, "flag_card", {"card_key": "KBN-1", "set": {"blocked_by": "KBN-2"}}) == {
        "key": "KBN-1",
        "flags": {},
    }, "blocked is a link, not a flag (docs/02)"

    before = _call(human, "get_card_raw", {"card_key": "KBN-1"})
    target = _call(human, "get_card_raw", {"card_key": "KBN-2"})
    assert before["stage"] == "ready" and target["stage"] == "backlog", (
        "the walk-in left a card outside the stage this walk wants it in"
    )
    assert before["links"] == [
        {"from_card": before["id"], "to_card": target["id"], "type": "blocked_by"}
    ], "the door write left no row for the release to leave behind"
    assert "BLOCKERS: KBN-2" in _call(agent, "get_card", {"card_key": "KBN-1"})["payload"], (
        "the derived view a pick reads did not name the open blocker by key"
    )

    # --- while the blocker is open: the pick excludes, the claim refuses by key ---
    pick = _call(agent, "next_task", {"project": "kaban"})
    assert pick.get("error", {}).get("code") == "NO_TASK", (
        f"the pick offered a card blocked by an open {target['key']}: {pick}"
    )

    claim = _call(agent, "claim_task", {"card_key": "KBN-1"})
    assert claim.get("error", {}).get("code") == "ILLEGAL_MOVE", (
        "the claim walked past an open blocker"
    )
    assert claim["error"]["details"] == {"blocked_by": ["KBN-2"]}, (
        "the refusal did not name the blocker in the vocabulary its caller speaks: "
        f"{claim['error']}"
    )
    assert "KBN-2" in claim["error"]["message"], "the refusal message hid its own blocker"
    for card_id in (before["id"], target["id"]):
        assert card_id not in json.dumps(claim), (
            "an id in that body is a fact the caller cannot act on (docs/06)"
        )
    assert _call(agent, "get_attempts", {"card_key": "KBN-1"}) == {"attempts": []}, (
        "the refused claim wrote an attempt row anyway"
    )

    # --- the walk: the blocker goes to done the way every card does ---
    _to_ready(call, human, "KBN-2")
    lease = _call(agent, "claim_task", {"card_key": "KBN-2"})
    assert lease.get("stage") == "in_progress", f"the blocker could not be claimed: {lease}"
    branch = "kaban/KBN-2-unblock-walk"
    assert _call(
        agent, "link_branch", {"card_key": "KBN-2", "branch": branch, "base": "main"}
    )["status"] == "open", (
        "the ledger did not learn where the blocker is worked"
    )
    assert _call(
        agent,
        "report_branch_state",
        {
            "card_key": "KBN-2",
            "branch": branch,
            "state": "merged",
            "head_sha": "deadbeef" * 5,
        },
    )["status"] == "merged", (
        "the ledger did not take the reported merge the done gate will read"
    )
    closed = _call(
        agent,
        "complete_attempt",
        {"attempt_id": lease["attempt"], "outcome": "success"},
    )
    assert closed.get("status") == "completed" and closed.get("outcome") == "success", (
        f"the blocker's attempt did not close honestly: {closed}"
    )
    assert _call(
        agent,
        "move_stage",
        {"card_key": "KBN-2", "to": "review_queue", "reason": "the walk's report is in"},
    )["stage"] == "review_queue", (
        "the producer could not put its own finished work into the queue"
    )
    # The state machine has one road into `done` (docs/02): review is mandatory,
    # and a reviewer may not be the actor that produced the attempt.
    assert _call(
        human,
        "move_stage",
        {"card_key": "KBN-2", "to": "in_review", "reason": "a different actor takes the review"},
    )["stage"] == "in_review", (
        "the mandatory review step refused the card"
    )
    assert _call(
        human,
        "move_stage",
        {"card_key": "KBN-2", "to": "done", "reason": "the ledger records the merged branch"},
    )["stage"] == "done", (
        "the blocker did not reach done through its own walk"
    )

    # --- the release: pickable and claimable again; the dead edge is gone ---
    pick = _call(agent, "next_task", {"project": "kaban"})
    assert "error" not in pick, f"the done blocker never released the pick: {pick}"
    assert pick["key"] == "KBN-1", f"the pick offered {pick['key']}, not the released card"
    assert pick["stage"] == "in_progress" and pick["attempt"] and pick["lease_expires_at"], (
        f"the offer did not arrive as a live lease: {pick}"
    )
    again = _call(agent, "claim_task", {"card_key": "KBN-1"})
    assert again.get("attempt") == pick["attempt"], (
        f"the claim of the released card did not succeed: {again}"
    )
    assert again["key"] == "KBN-1" and again["stage"] == "in_progress", (
        "the holder's re-claim answered something other than its own lease"
    )

    after = _call(human, "get_card_raw", {"card_key": "KBN-1"})
    assert after["links"] == [], (
        "the merged report did not remove the dead edge (07-merging, KBN-79): the row "
        "points at a merged card and means nothing — and the release did not put it back"
    )
    assert after["stage"] == "in_progress", "the released card is not being worked"
    assert _call(human, "get_card_raw", {"card_key": "KBN-2"})["stage"] == "done", (
        "the blocker is not done, so the release below proves nothing"
    )
    assert "BLOCKERS: none" in _call(agent, "get_card", {"card_key": "KBN-1"})["payload"], (
        "the derived view still reads a done target as blocking"
    )
