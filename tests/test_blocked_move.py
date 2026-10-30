"""KBN-26: the move blocked from `in_progress` names its blocker by key, not by id.

`tests/test_blocker_release.py` pinned one half of this vocabulary: after KBN-14
the *claim* refusal answers `ILLEGAL_MOVE` with `details.blocked_by` holding card
**keys**. The same decision sits on the other road into the stage — `move_stage`
entering `in_progress`, which docs/02 gives to the live lease — and that call site
was still answering with the card ids `card_links` stores (docs/03). The shape is
proven here, not restated: message and `details.blocked_by` carry `KBN-2`, and
neither card's id appears anywhere in the body a caller actually receives, because
no call this door offers takes a card id — an id in that body is a fact nobody can
act on, while the key is exactly the next move (`finish KBN-2`).

The walk is the only one that reaches this guard at all, and it is worth naming why.
`ready -> in_progress` is the only road in (docs/02), and the guard on that road
demands the mover hold the live lease; a claim itself moves the card to
`in_progress`, and a move never closes a lease. So the card has to be `ready`
**while a lease is alive** — which is the state a real worker is in when a
blocker appears mid-attempt: claim, then a `blocked_by` link written through the
door, then the holder's own legal move back to `ready` (the failed-attempt road,
lease intact), then the attempt to go back to work. That last call is the one this
file exists for.

What stays out, on the card's own instruction: nothing here changes **when** a link
counts as blocking — the predicate under `blocking_open` is read unchanged — and no
link is deleted by anything in the walk, because automatic removal of a link whose
target went `done` is M2 machinery (docs/02, 07-merging). So the assertions after
the refusal are that it wrote nothing at all: the card is still in `ready`, the
blocking row is still on it, and the same leased attempt row is still live.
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
    """The two legal moves that put a fresh card where a claim may reach it."""

    for stage in ("refinement", "ready"):
        answer = _call(
            token,
            "move_stage",
            {"card_key": key, "to": stage, "reason": f"walk-in: {key} enters the {stage} stage"},
        )
        assert "error" not in answer, f"the board refused the move into {stage}: {answer}"


def test_the_blocked_move_into_in_progress_answers_with_keys(played, call) -> None:
    """A blocker that appears mid-lease, refused on the way back in: keys in the body.

    Every step below is a call some caller could make, and every assertion is on the
    body that call answered or the rows the board read back afterwards — no re-reading
    of the guard's source, and no assertion that merely notes a helper exists.
    """

    human = str(played["tokens"]["kaban"])  # the project owner, whose moves open the queue
    agent = _agent(call, "move-guard-reader", 1)
    _blocker(call, "the link that appears while a lease is live")

    _to_ready(call, human, "KBN-1")

    # A live lease first: without one, the call this file is about answers
    # `NOT_LEASE_HOLDER` and proves nothing about the blocker guard under it.
    lease = _call(agent, "claim_task", {"card_key": "KBN-1"})
    assert lease.get("stage") == "in_progress", f"the card could not be claimed: {lease}"
    attempt = str(lease["attempt"])

    # The link appears mid-lease, through the door, exactly as docs/06 types it:
    # `flag_card` routes `set: {blocked_by: key}` to a link row and sets no flag.
    assert _call(agent, "flag_card", {"card_key": "KBN-1", "set": {"blocked_by": "KBN-2"}}) == {
        "key": "KBN-1",
        "flags": {},
    }, "blocked is a link, not a flag (docs/02)"

    before = _call(human, "get_card_raw", {"card_key": "KBN-1"})
    target = _call(human, "get_card_raw", {"card_key": "KBN-2"})
    assert before["stage"] == "in_progress" and target["stage"] == "backlog", (
        "the link write moved a card, so no mid-lease blocker is on this walk"
    )
    assert before["links"] == [
        {"from_card": before["id"], "to_card": target["id"], "type": "blocked_by"}
    ], "the door write left no blocking row for the refusal to name"

    # The holder puts its own card back to `ready` — a legal move out of
    # `in_progress` for the lease holder, and one that leaves the lease alive. This
    # is the state the guard is written for: `ready` under a live lease.
    assert _call(
        agent,
        "move_stage",
        {"card_key": "KBN-1", "to": "ready", "reason": "the holder steps back before going in"},
    )["stage"] == "ready", (
        "the state machine refused the move that sets this walk up"
    )
    live = [row["attempt"] for row in _call(agent, "whoami", {})["leases"]]
    assert attempt in live, (
        f"the lease died, so the refusal below answers the lease guard and proves nothing: {live}"
    )

    moved = _call(
        agent,
        "move_stage",
        {"card_key": "KBN-1", "to": "in_progress", "reason": "the holder returns to its own card"},
    )
    assert moved.get("error", {}).get("code") == "ILLEGAL_MOVE", (
        f"the move walked past an open blocker, or answered the wrong guard: {moved}"
    )
    assert moved["error"]["details"] == {"blocked_by": ["KBN-2"]}, (
        "the refusal did not name the blocker in the vocabulary its caller speaks: "
        f"{moved['error']}"
    )
    assert "KBN-2" in moved["error"]["message"], "the refusal message hid its own blocker"
    for card_id in (before["id"], target["id"]):
        assert card_id not in json.dumps(moved), (
            "an id in that body is a fact the caller cannot act on (docs/06)"
        )

    # The refusal wrote nothing, and above all it removed no link: which links block
    # is untouched, and unblocking machinery is M2 (docs/02).
    after = _call(human, "get_card_raw", {"card_key": "KBN-1"})
    assert after["stage"] == "ready", "the refused move moved the card anyway"
    assert after["links"] == before["links"], (
        "the refusal deleted the blocking row: release is not removal, and removal is M2"
    )
    rows = _call(agent, "get_attempts", {"card_key": "KBN-1"})["attempts"]
    assert [row["attempt"] for row in rows] == [attempt] and rows[0]["status"] == "leased", (
        f"the refused move ended or replaced the live lease: {rows}"
    )
    assert "BLOCKERS: KBN-2" in _call(agent, "get_card", {"card_key": "KBN-1"})["payload"], (
        "the derived view a pick reads no longer names the open blocker by key"
    )
