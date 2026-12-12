"""SQL for `cards` and `card_links` (docs/09: repo.py owns the SQL).

Column names written here are the docs/03 DDL names; nothing else reads them
except the row models in `models.py`. The one table read here that is **not**
this module's is the audit row that says who wrote a link — a cross-module read,
which is legal while there is one database; the bus stays the only writer of it.
"""

from __future__ import annotations

import json

from sqlalchemy import delete, insert, select, update

from ...core.dtime import now_text
from ...core.ulid import new_ulid
from ...events.bus import EVENTS_TABLE
from .columns import ScanColumns
from .models import CARD_LINKS, CARDS, CardRow, LinkRow

WRITABLE = (
    "stage",
    "priority",
    "min_level",
    "domain",
    "labels",
    "flags",
    "title_en",
    "description_en",
    "i18n",
    "acceptance",
    "verification",
    "context_pointers",
    "docs_notes",
    "branch",
    "canonical_hash",
    "assignee_actor_id",
)


async def find(conn, ref: str) -> CardRow | None:
    """A card by key (`KBN-42`) or by id (docs/04: humans address cards by key)."""

    found = await conn.execute(select(CARDS).where((CARDS.c.id == ref) | (CARDS.c.key == ref)))
    hit = found.first()
    if hit is None:
        return None
    return CardRow(**hit._asdict())


async def list_cards(
    conn,
    *,
    project_id: str,
    stage: str | None = None,
    stage_in: set[str] | None = None,
) -> list[CardRow]:
    """Queue reads, ordered by the docs/03 queue index columns.

    The project is not optional (docs/06 `list_cards`, 09-server-internals): a
    queue read is one project's queue, so a caller has to say which one it
    means. A read with no project would be a scan of every project the store
    holds, and no caller of this function has ever asked for one.
    """

    stmt = select(CARDS).where(CARDS.c.project_id == project_id)
    if stage is not None:
        stmt = stmt.where(CARDS.c.stage == stage)
    if stage_in is not None:
        stmt = stmt.where(CARDS.c.stage.in_(sorted(stage_in)))
    stmt = stmt.order_by(
        CARDS.c.priority,
        CARDS.c.stage,
        CARDS.c.project_id,
        CARDS.c.key,
    )
    return [CardRow(**hit._asdict()) for hit in await conn.execute(stmt)]


async def distinct_labels(
    conn, *, project_id: str, scan: ScanColumns | None = None
) -> list[str]:
    """Every label some card of one named project carries, sorted and deduped.

    M1 keeps no label registry, so "known to this build" can only be read off the
    rows: a `list_cards` filter naming a label has nothing else to resolve against,
    and the refusal for an unresolved one has to carry this same list (the `known`
    list of 06-conventions) or the caller is sent off guessing. The project is
    required because that list is the answer a refusal hands a caller: unscoped, it
    would name one project's vocabulary to a caller scoped to another (docs/06
    `list_cards`). The JSON parse lives here because the column read lives here
    (docs/09: repo owns the SQL); no JSON function appears in the statement, because
    that would be a driver dialect and the deployment store is PostgreSQL (09-Stack).

    This read **is** a scan in the sense docs/06 06-conventions means (KBN-50): it
    consults the `labels` column once per row, so one row of this project holding
    text that will not parse refuses the ask rather than contributing nothing to
    the vocabulary. A damaged row is never skipped into a partial answer — the
    `known` list an `UNKNOWN_LABEL` refusal hands a caller is built out of these
    very rows, so a vocabulary with a hole in it would be a board the caller
    cannot trust. A caller mid-scan passes its own `scan` guard so the damage this
    read found is named in the **same** refusal as the damage the rest of its scan
    finds, one refusal naming every row; with no guard passed, this read refuses
    for itself. The card `key` is selected because a refusal names the damaged row
    the way its caller can re-type it — by key, never by id (docs/06: an id in a
    refusal body is a fact the caller cannot act on).
    """

    stmt = select(CARDS.c.key, CARDS.c.labels).where(CARDS.c.project_id == project_id)
    guard = ScanColumns() if scan is None else scan
    found: set[str] = set()
    for hit in await conn.execute(stmt):
        parsed = guard.parse("labels", hit[1], card_key=hit[0])
        if parsed is None:
            continue
        found.update(str(label) for label in parsed)
    if scan is None:
        guard.refuse()
    return sorted(found)


async def insert_card(
    conn,
    *,
    project_id: str,
    number: int,
    key: str,
    created_by: str,
    title_en: str,
    fields: dict,
) -> CardRow:
    row = CardRow(
        id=new_ulid(),
        project_id=project_id,
        number=number,
        key=key,
        created_by=created_by,
        title_en=title_en,
        created_at=now_text(),
        updated_at=now_text(),
        **fields,
    )
    await conn.execute(
        insert(CARDS).values(
            id=row.id,
            project_id=row.project_id,
            number=row.number,
            key=row.key,
            created_by=row.created_by,
            title_en=row.title_en,
            created_at=row.created_at,
            updated_at=row.updated_at,
            **{name: getattr(row, name) for name in fields},
        )
    )
    return row


async def write_fields(conn, card_id: str, fields: dict) -> None:
    """Whitelisted column writes; the service layer decides what is writable."""

    unknown = sorted(set(fields) - set(WRITABLE))
    if unknown:
        raise ValueError(f"columns {unknown} are not writable: programming defect, not a rejection")
    await conn.execute(
        update(CARDS).where(CARDS.c.id == card_id).values(**fields, updated_at=now_text())
    )


async def touch(conn, *, card_id: str) -> None:
    """`cards.updated_at` for a mutation that changed no card column.

    A link row is not a card column, so `write_fields` would be a lie here: the card
    itself keeps every one of its own values. docs/09 still asks that a mutation and its
    audit row land together, and this is the half that says the card was touched.
    """

    await conn.execute(
        update(CARDS).where(CARDS.c.id == card_id).values(updated_at=now_text())
    )


async def insert_link(conn, *, from_card: str, to_card: str, type: str) -> LinkRow:
    row = LinkRow(from_card=from_card, to_card=to_card, type=type)
    await conn.execute(
        insert(CARD_LINKS).values(
            from_card=row.from_card,
            to_card=row.to_card,
            type=row.type,
        )
    )
    return row


async def delete_link(conn, *, from_card: str, to_card: str, type: str) -> None:
    await conn.execute(
        delete(CARD_LINKS).where(
            (CARD_LINKS.c.from_card == from_card)
            & (CARD_LINKS.c.to_card == to_card)
            & (CARD_LINKS.c.type == type)
        )
    )


async def links_of(conn, *, card_id: str, type: str | None = None) -> list[LinkRow]:
    stmt = select(CARD_LINKS).where(CARD_LINKS.c.from_card == card_id)
    if type is not None:
        stmt = stmt.where(CARD_LINKS.c.type == type)
    return [LinkRow(**hit._asdict()) for hit in await conn.execute(stmt)]


async def link_targets(conn, *, card_id: str) -> list[tuple[str, str]]:
    """Every link this card carries, as the other card's **key** and the link type.

    `card_links` stores ids (docs/03), while the caller of `unlink_card` speaks keys: a
    refusal that lists the types of links pointing at the very card the caller was just
    told it has no link to says nothing the caller can act on. So this reads the fact back
    in the vocabulary it was asked in — the docs/06 `unlink_card` row promises "the refusal
    names the links it **does** record", and a key is the only form of that promise a
    caller can use to fix a wrong `to_card_key`. Ordered by key then type: a refusal body
    that shuffles between runs is one a test cannot pin and an agent cannot diff.
    """

    stmt = (
        select(CARDS.c.key, CARD_LINKS.c.type)
        .select_from(CARD_LINKS)
        .join(CARDS, CARDS.c.id == CARD_LINKS.c.to_card)
        .where(CARD_LINKS.c.from_card == card_id)
        .order_by(CARDS.c.key, CARD_LINKS.c.type)
    )
    return [(hit[0], hit[1]) for hit in await conn.execute(stmt)]


async def linked_from(conn, *, card_id: str, type: str) -> list[str]:
    """Reverse links — the `idx_links_to` query (docs/03)."""

    stmt = select(CARD_LINKS.c.from_card).where(
        (CARD_LINKS.c.to_card == card_id) & (CARD_LINKS.c.type == type)
    )
    return [hit[0] for hit in await conn.execute(stmt)]


async def who_linked(conn, *, from_card: str, to_card: str, type: str) -> str | None:
    """The actor whose `card.linked` row wrote this link, or None if none did.

    `card_links` is three columns and a PK (docs/03) — there is no creator column — so
    who wrote a link is an audit fact, not a card fact: the bus published the `card.linked`
    row in the same transaction as the link itself. Newest match wins, because a link can
    be deleted and written again and the older row is history, not the fact in force.
    docs/02 and docs/06 make that fact the level gate for `unlink_card` ("a link the
    bearer itself created"), so it is read here rather than invented by the caller.
    """

    stmt = (
        select(EVENTS_TABLE.c.actor_id, EVENTS_TABLE.c.payload)
        .where((EVENTS_TABLE.c.type == "card.linked") & (EVENTS_TABLE.c.card_id == from_card))
        .order_by(EVENTS_TABLE.c.id.desc())
    )
    for hit in await conn.execute(stmt):
        written = json.loads(hit[1])
        if written.get("to_card") == to_card and written.get("type") == type:
            return hit[0]
    return None


async def open_ids(conn, card_ids: list[str]) -> list[str]:
    """Cards among `card_ids` whose stage is not `done`."""

    if not card_ids:
        return []
    stmt = select(CARDS.c.id).where((CARDS.c.id.in_(card_ids)) & (CARDS.c.stage != "done"))
    return [hit[0] for hit in await conn.execute(stmt)]


async def comments_for_card(conn, card_id: str) -> list:
    """Comment events for one card, newest first (docs/06 `get_comments`).

    A comment is an event row (03-notes): ``type='comment.added'``, payload
    ``{text}``. The read is scoped to one card's comments and ordered by
    ``events.id`` descending, so the newest comment comes first. The SQL
    lives here (docs/09: repo.py owns the SQL); the guard and the projection
    live in the service.
    """
    stmt = (
        select(EVENTS_TABLE)
        .where(EVENTS_TABLE.c.type == "comment.added")
        .where(EVENTS_TABLE.c.card_id == card_id)
        .order_by(EVENTS_TABLE.c.id.desc())
    )
    return list(await conn.execute(stmt))
