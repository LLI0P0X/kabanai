"""Every connection the server opens enforces docs/03's foreign keys (docs/09-enforcement, KBN-5).

`PRAGMA foreign_keys` is per connection and off by default, so the FK clauses
docs/03 writes on nearly every reference column are decoration for the connections
the server opens: only the migration revision that built the DDL turned the pragma
on, and it turned it on for its own connection alone. Left that way, a `card_links`
row pointing at a card that does not exist lands quietly, and the next query that
follows the link finds nothing — a board state nothing downstream can notice or
repair (docs/09 names this switch, and names the connection that has to set it).

Two paths are asked for, because docs/09 names both: the **write** transaction
(a mutation the transaction must refuse, with nothing committed) and the **read**
connection (a query path that must not turn into a silent write). The setting is
also read back on each of them rather than inferred from the refusal — and read back
*inside* the write transaction, where a pragma issued too late would be inert:
once a transaction is open, SQLite ignores it, so an answer of 1 there is only
reachable when the pragma preceded `BEGIN`.

The setting is read back as `core.db`'s own `FK_SETTING`, so the test asks about the
pragma the engine wires in rather than a spelling it could have invented.

The violation is asked for at the SQL layer (`cards.repo`) on purpose. `cards.service.link`
resolves both refs before it writes, so a validated call could never reach the pragma,
and a test that went through it would ask nothing of the thing docs/09 is about. The
legal link below is the control: FK enforcement that refused *every* write would look
green on the refusals alone.
"""

import asyncio

from kabanai.core.db import FK_SETTING, readonly, transaction
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.cards.repo import insert_link, links_of
from kabanai.modules.cards.service import find_card, link
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError

#: SQLite's own words for a reference docs/03 forbids.
CONSTRAINT = "FOREIGN KEY constraint failed"

#: `card_links.to_card` FKs to `cards.id` (docs/03). No board object can carry this
#: id, so a row written with it dangling is the violation docs/09 is about.
GHOST = "ghost-card-that-is-not-on-any-board"


async def _settings() -> tuple[int, int]:
    """The pragma as each connection the server opens reports it: (read, write)."""

    async with readonly() as conn:
        read = (await conn.execute(sa_text(FK_SETTING))).fetchone()[0]
    async with transaction() as conn:
        written = (await conn.execute(sa_text(FK_SETTING))).fetchone()[0]
    return read, written


async def _refusal(card_ref: str, *, read: bool) -> str:
    """One dangling `card_links` write through one path; the refusal's text, or "" if it landed."""

    opened = readonly() if read else transaction()
    try:
        async with opened as conn:
            card = await find_card(conn, card_ref)
            await insert_link(conn, from_card=card.id, to_card=GHOST, type="blocked_by")
    except IntegrityError as exc:
        return str(exc)
    return ""


async def _open_blockers(card_ref: str) -> list[str]:
    """The cards one card is blocked by, as the board reads them back."""

    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return [row.to_card for row in await links_of(conn, card_id=card.id, type="blocked_by")]


async def _legal_link(from_ref: str, to_ref: str, actor_name: str) -> str:
    """One legal `blocked_by` link through the service layer; the target it named."""

    async with transaction() as conn:
        row = await link(
            conn,
            from_ref=from_ref,
            to_ref=to_ref,
            type="blocked_by",
            actor_id=(await actor_of(conn, actor_name)).id,
        )
        return row.to_card


def test_a_dangling_reference_is_refused_on_every_connection(board, call) -> None:
    """FKs carry on read and write connections alike, and nothing lands (docs/09-enforcement)."""

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", "fk anchor"],
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", "fk target"],
    ):
        code, _result, err = call(argv)
        assert code == 0, f"the board refused the setup walk: {err}"

    read_pragma, write_pragma = asyncio.run(_settings())
    assert (read_pragma, write_pragma) == (1, 1), (
        f"the server answers foreign_keys = {read_pragma} read and {write_pragma} write: "
        "docs/03's FK clauses are decoration on that connection (docs/09-enforcement)"
    )

    for label, read in (("read connection", True), ("write transaction", False)):
        body = asyncio.run(_refusal("KBN-1", read=read))
        assert CONSTRAINT in body, (
            f"the FK-violating link landed on the {label}: {body!r}"
        )

    landed_on = asyncio.run(_legal_link("KBN-1", "KBN-2", "llipox"))
    blockers = asyncio.run(_open_blockers("KBN-1"))
    assert blockers == [landed_on], (
        f"the board believes KBN-1 is blocked by {blockers}, not by the one legal link {landed_on}"
    )
    assert GHOST not in blockers, (
        "a link to a card that does not exist is on the board, so the FK-violating write landed"
    )
