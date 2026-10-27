"""SQL for `cards` and `card_links` (docs/09: repo.py owns the SQL).

Column names written here are the docs/03 DDL names; nothing else reads them
except the row models in `models.py`.
"""

from __future__ import annotations

from sqlalchemy import delete, insert, select, update

from ...core.dtime import now_text
from ...core.ulid import new_ulid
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
    project_id: str | None = None,
    stage: str | None = None,
    stage_in: set[str] | None = None,
) -> list[CardRow]:
    """Queue reads, ordered by the docs/03 queue index columns."""

    stmt = select(CARDS)
    if project_id is not None:
        stmt = stmt.where(CARDS.c.project_id == project_id)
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


async def linked_from(conn, *, card_id: str, type: str) -> list[str]:
    """Reverse links — the `idx_links_to` query (docs/03)."""

    stmt = select(CARD_LINKS.c.from_card).where(
        (CARD_LINKS.c.to_card == card_id) & (CARD_LINKS.c.type == type)
    )
    return [hit[0] for hit in await conn.execute(stmt)]


async def open_ids(conn, card_ids: list[str]) -> list[str]:
    """Cards among `card_ids` whose stage is not `done`."""

    if not card_ids:
        return []
    stmt = select(CARDS.c.id).where((CARDS.c.id.in_(card_ids)) & (CARDS.c.stage != "done"))
    return [hit[0] for hit in await conn.execute(stmt)]
