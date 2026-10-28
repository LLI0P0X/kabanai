"""KBN-3: the shapes the queue and a card hand out, at the service tier (docs/06).

`list_cards` promises compact rows and nothing else, `get_card_raw` promises the
whole card with its JSON columns as JSON and the links docs/04 calls derived, and
`next_task` promises that a domain request narrows the actor's own domains and
never widens them. tests/test_mcp_tools.py proves the same answers reach a client
over the wire; here the services are asked directly, so a transport bug cannot
hide behind an equality assertion.

The CLI walks stay synchronous (the CLI owns an event loop) and read the board
through `asyncio.run` around a helper, the pattern tests/test_budget_caps.py uses.
"""

import asyncio
import json

import pytest
from kabanai.core.db import readonly, transaction
from kabanai.core.errors import NO_TASK, Rejected
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.actors.service import authenticate
from kabanai.modules.attempts.service import next_task
from kabanai.modules.cards.service import find_card, link, list_rows, raw


def _open(call) -> None:
    """The project every test here adds cards to — an upgraded board arrives empty."""

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0


def _add(title: str, *, domain: str, priority: int) -> list[str]:
    """One card on the test board, in a named domain at a named priority."""

    return [
        "card",
        "add",
        "--project",
        "kaban",
        "--actor",
        "llipox",
        "--title",
        title,
        "--domain",
        domain,
        "--priority",
        str(priority),
    ]


def _to_ready(key: str) -> list[list[str]]:
    """The two moves a `backlog` card needs before a claim or a pick is legal."""

    return [
        ["card", "move", key, "--to", "refinement", "--actor", "llipox", "--reason", "spec"],
        ["card", "move", key, "--to", "ready", "--actor", "llipox", "--reason", "shaped"],
    ]


async def _queue(*, domain: str | None = None, limit: int | None = None) -> list[dict]:
    """The board's own queue rows, in queue order, narrowed and cut as asked."""

    async with readonly() as conn:
        return await list_rows(conn, project_ref="kaban", domain=domain, limit=limit)


async def _fields(card_ref: str) -> dict:
    """One card exactly as the service hands it: columns parsed, links derived."""

    async with readonly() as conn:
        return await raw(conn, card_ref=card_ref)


async def _ids(*refs: str) -> list[str]:
    """The ids behind card keys — a link names ids, never the keys a test typed."""

    async with readonly() as conn:
        return [(await find_card(conn, ref)).id for ref in refs]


async def _block(from_ref: str, to_ref: str) -> None:
    """One `blocked_by` link, written through the service that owns it (docs/02)."""

    async with transaction() as conn:
        await link(
            conn,
            from_ref=from_ref,
            to_ref=to_ref,
            type="blocked_by",
            actor_id=(await actor_of(conn, "llipox")).id,
        )


async def _pick(token: str, domains: list[str] | None) -> dict:
    """`next_task` at the service tier: the bearer, then the server's own pick."""

    async with transaction() as conn:
        who = await authenticate(conn, presentation=token)
        card, attempt = await next_task(
            conn,
            project_ref="kaban",
            actor_id=who.id,
            domains=domains,
        )
        return {"key": card.key, "attempt": attempt.id}


def test_the_rows_carry_only_the_columns_an_agent_selects_on(board, call) -> None:
    """docs/06 `list_cards`: compact rows; the prose belongs to `get_card`."""

    description = " ".join(f"word{i}" for i in range(40))
    _open(call)
    code, _body, err = call(
        [*_add("a card with prose", domain="code", priority=2), "--description", description]
    )
    assert code == 0, f"the board refused the card: {err}"
    rows = asyncio.run(_queue())
    assert len(rows) == 1, "one card on the board, one row out"
    assert set(rows[0]) == {"key", "title", "priority", "stage", "min_level"}, "the compact five"
    assert description not in json.dumps(rows), "prose belongs to get_card, not to a scan"


def test_a_cut_keeps_the_queue_not_the_insertion_order(board, call) -> None:
    """docs/06: `limit` cuts the queue's own order, so the queue decides what survives."""

    _open(call)
    for title, priority in (("added first, kept last", 3), ("added second", 1), ("added third", 2)):
        assert call(_add(title, domain="code", priority=priority))[0] == 0
    rows = asyncio.run(_queue(limit=2))
    assert [row["key"] for row in rows] == ["KBN-2", "KBN-3"], (
        "the cut kept the priority order, not the order the cards were added"
    )
    assert [row["priority"] for row in rows] == [1, 2], "the queue is sorted before it is cut"


def test_a_domain_narrows_the_rows_without_losing_the_rest(board, call) -> None:
    """docs/06 `list_cards` takes a `domain?`; the two halves add up to the whole."""

    _open(call)
    for title, domain in (("a code card", "code"), ("a docs card", "docs")):
        assert call(_add(title, domain=domain, priority=2))[0] == 0
    code_rows = asyncio.run(_queue(domain="code"))
    docs_rows = asyncio.run(_queue(domain="docs"))
    assert [row["key"] for row in code_rows] == ["KBN-1"]
    assert [row["key"] for row in docs_rows] == ["KBN-2"]
    assert len(asyncio.run(_queue())) == len(code_rows) + len(docs_rows)


def test_the_json_columns_arrive_as_structures_not_as_text(board, call) -> None:
    """docs/06 `get_card_raw`: a tool acts on fields, so they arrive typed."""

    _open(call)
    code, _body, err = call(
        [
            *_add("a card with structure", domain="code", priority=2),
            "--label",
            "docs",
            "--acceptance",
            "a1|it renders|test",
            "--verification",
            "uv run pytest -q|the card's own run",
            "--pointer",
            "docs/06-mcp-api.md|the tool table",
        ]
    )
    assert code == 0, f"the board refused the card: {err}"
    fields = asyncio.run(_fields("KBN-1"))
    assert fields["labels"] == ["docs"], "the column arrives as a list"
    assert fields["flags"] == {}, "the column arrives as a mapping, not as text"
    assert [entry["id"] for entry in fields["acceptance"]] == ["a1"]
    assert [entry["cmd"] for entry in fields["verification"]] == ["uv run pytest -q"]
    assert [entry["path"] for entry in fields["context_pointers"]] == ["docs/06-mcp-api.md"]
    assert fields["links"] == [], "a card that carries no links says so with an empty list"


def test_the_links_a_card_carries_are_derived_rows(board, call) -> None:
    """docs/04 calls the links derived: they are the link rows, not a card column."""

    _open(call)
    for title in ("the blocker", "the blocked"):
        assert call(_add(title, domain="code", priority=2))[0] == 0
    asyncio.run(_block("KBN-2", "KBN-1"))
    blocker, blocked = asyncio.run(_ids("KBN-1", "KBN-2"))
    fields = asyncio.run(_fields("KBN-2"))
    assert fields["links"] == [{"from_card": blocked, "to_card": blocker, "type": "blocked_by"}], (
        "the link is the row, addressed by id"
    )


def test_the_pick_narrows_the_actor_domains_and_never_widens(board, call) -> None:
    """docs/06 M1 amendment: an out-of-domain request answers `NO_TASK`, not "anyone"."""

    _open(call)
    code, _body, err = call(
        ["agent", "add", "code-only", "--project", "kaban", "--level", "1", "--domain", "code"]
    )
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", "code-only"])
    assert code == 0, f"the board refused to mint a token: {err}"
    token = str(body["token"])
    for title, domain in (("a code card", "code"), ("a docs card", "docs")):
        assert call(_add(title, domain=domain, priority=2))[0] == 0
    for key in ("KBN-1", "KBN-2"):
        for argv in _to_ready(key):
            assert call(argv)[0] == 0, "the board refused a legal move to ready"
    with pytest.raises(Rejected) as failure:
        asyncio.run(_pick(token, ["docs"]))
    assert failure.value.data.code is NO_TASK, "an out-of-domain pick is a named refusal"
    details = failure.value.data.details
    assert details is not None, "the refusal names what was asked for"
    assert details["requested"] == ["docs"], "and it names it as the request, not as the queue"
    picked = asyncio.run(_pick(token, None))
    assert picked["key"] == "KBN-1", "an unrestricted request still cannot widen the actor's own"
    assert asyncio.run(_fields("KBN-2"))["stage"] == "ready", "the docs card never left the queue"
