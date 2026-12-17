"""KBN-79 empties the boundary list: every tool docs/06's table names now acts.

docs/06's "Declared, not built" kept a tool's signature in the table and
installed it on the door, so a client discovered the gap instead of guessing
that a missing tool is a bug, and the boundary answered one body —
`NOT_IMPLEMENTED` — reading no board. Four rows left that list as M2 built the
service behind them, one per card: `record_review` (KBN-73), `create_subtask`
(KBN-74), `split_card` (KBN-75) and — the last — `request_merge` (KBN-79),
whose gates tests/test_request_merge.py now walks.

What the boundary owed a client survives the build, and is what remains here:

* the **signature** — the built row still declares the arguments its table row
  declares (`request_merge` keeps `card_key`), so a client written against
  docs/06 still compiles its call against the door;
* the **silence** — a call that grants nothing writes nothing: the grant is a
  read that publishes no event (docs/07-merging), so the refusal of an
  unreviewed card leaves the board exactly as it was;
* and the row **reads the board** now — the answer is the built tool's reading
  of the card (an unreviewed card answers the review gate's `ILLEGAL_MOVE`
  naming it), never `NOT_IMPLEMENTED`. The example the boundary carried (an L1
  caller refused `LEVEL_REQUIRED` by the board's own check, never silently
  passed) moved to tests/test_request_merge.py with the tool, the way KBN-73,
  KBN-74 and KBN-75 moved theirs to the file that walked the built tool.

The wire helper is the one tests/test_reviews_module.py uses: a door of its
own per call, the bearer presented as the MCP stack presents it, and the
structured body read back as the client reads it.
"""

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.mcp import Door
from kabanai.modules.cards.service import list_rows, raw
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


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


async def _written() -> tuple[int, tuple[str, str, str], int]:
    """Everything a granting call could have written, in one comparable shape.

    Every audit row on the board, one card's exact `updated_at` and stage, and how
    many cards the project owns: the grant is a read (docs/07-merging), so a call
    that refuses — or one that grants — mints no row, moves no stage and audits
    no write.
    """

    async with readonly() as conn:
        events = len(await feed(conn))
        card = await raw(conn, card_ref="KBN-1")
        rows = await list_rows(conn, project_ref="kaban")
    return events, (card["key"], card["updated_at"], card["stage"]), len(rows)


async def test_the_last_built_row_still_declares_its_signature() -> None:
    """Discovery is the promise that survives the build: the signature stays.

    docs/06's bullet keeps a built row's signature in the table — a client
    written against docs/06 still compiles its call against the door — so the
    last boundary, now built, still declares the one argument its row declares.
    """

    async with Client(Door().server, raise_exceptions=True) as client:
        listed = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
    assert listed["request_merge"].get("required", []) == ["card_key"], (
        "the built row stopped declaring its row's argument"
    )


async def test_the_built_row_reads_the_board_and_writes_nothing(played) -> None:
    """The boundary is gone: the answer is the built tool's reading of the card.

    `request_merge` on a card that has not passed review answers the review
    gate's refusal — `ILLEGAL_MOVE` naming the card and the stage the board
    read — never `NOT_IMPLEMENTED`, and the call writes nothing across it: the
    feed count, one card's exact `updated_at` and the project's card count are
    what they were before (the grant is a read; docs/07-merging).
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    before = await _written()
    body = await _wire(tokens["kaban"], "request_merge", {"card_key": "KBN-1"})
    assert body["error"]["code"] == "ILLEGAL_MOVE", (
        f"the built row answered the boundary, or a gate it does not own: {body}"
    )
    assert body["error"]["details"] == {"card": "KBN-1", "stage": "backlog"}, (
        f"the refusal did not carry the board fact it read: {body}"
    )
    assert await _written() == before, "a grant that refuses wrote something anyway"