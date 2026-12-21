"""SQL for `attempts` (docs/09: repo.py owns the SQL, no rules here).

A lease is live iff `status='leased' AND lease_expires_at > now` (docs/03-notes)
— every lease question below is that one query.

The one table read here that is **not** this module's is `cards`, in the stats
read's join (KBN-86) and the costs dashboard's (KBN-90): a cross-module read,
legal while there is one database (the `cards.repo` header names the same fact
for its own audit-row read). The join scopes the row set by the card's project
— docs/09: keep scoping every query by project — and carries each row's card
**key**, the vocabulary a refusal names a damaged row in (docs/06: an id in a
refusal body is a fact the caller cannot act on).
"""

from __future__ import annotations

from sqlalchemy import insert, select, update

from ...core.dtime import expired, now_text
from ...core.ulid import new_ulid
from ..cards.models import CARDS
from .models import ATTEMPTS, AttemptRow


async def find(conn, attempt_id: str) -> AttemptRow | None:
    found = await conn.execute(select(ATTEMPTS).where(ATTEMPTS.c.id == attempt_id))
    hit = found.first()
    if hit is None:
        return None
    return AttemptRow(**hit._asdict())


async def for_card(conn, *, card_id: str, limit: int | None = None) -> list[AttemptRow]:
    """Debrief history, newest first — the `idx_attempts_card` query (docs/03)."""

    stmt = (
        select(ATTEMPTS).where(ATTEMPTS.c.card_id == card_id).order_by(ATTEMPTS.c.started_at.desc())
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return [AttemptRow(**hit._asdict()) for hit in await conn.execute(stmt)]


async def live_lease(conn, *, card_id: str) -> AttemptRow | None:
    for row in await for_card(conn, card_id=card_id):
        if row.status == "leased" and not expired(row.lease_expires_at):
            return row
    return None


async def latest_attempt(conn, *, card_id: str) -> AttemptRow | None:
    rows = await for_card(conn, card_id=card_id, limit=1)
    return rows[0] if rows else None


async def dead_leases(conn) -> list[AttemptRow]:
    """Live rows whose lease has died — the housekeeping sweep (docs/03-notes)."""

    rows = await conn.execute(select(ATTEMPTS).where(ATTEMPTS.c.status == "leased"))
    return [AttemptRow(**hit._asdict()) for hit in rows if expired(hit.lease_expires_at)]


async def live_for(conn, *, actor_id: str) -> list[AttemptRow]:
    """Live leases one actor holds; `whoami` and the capacity filter read this."""

    found = await conn.execute(select(ATTEMPTS).where(ATTEMPTS.c.actor_id == actor_id))
    return [
        AttemptRow(**hit._asdict())
        for hit in found
        if hit.status == "leased" and not expired(hit.lease_expires_at)
    ]


async def live_count(conn, *, actor_id: str) -> int:
    return len(await live_for(conn, actor_id=actor_id))


async def for_actor_in_project(
    conn, *, actor_id: str, project_id: str
) -> list[tuple[AttemptRow, str]]:
    """The attempts one actor produced on one project's cards, each paired with
    its card's **key** (docs/08 Agents: per-agent stats, KBN-86).

    The join reads `cards` cross-module (the module header names the fact) for
    the two reasons the stats read owes: the row set is scoped by the card's
    project like every query on this board (docs/09), and the read's scan
    names a damaged row's card by key — the vocabulary a caller can act on
    (docs/06). Ordered by `started_at`: the row's life order, stable across
    reads.
    """

    stmt = (
        select(ATTEMPTS, CARDS.c.key)
        .select_from(ATTEMPTS)
        .join(CARDS, CARDS.c.id == ATTEMPTS.c.card_id)
        .where(ATTEMPTS.c.actor_id == actor_id)
        .where(CARDS.c.project_id == project_id)
        .order_by(ATTEMPTS.c.started_at)
    )
    rows: list[tuple[AttemptRow, str]] = []
    for hit in await conn.execute(stmt):
        data = hit._asdict()
        card_key = str(data.pop("key"))
        rows.append((AttemptRow(**data), card_key))
    return rows


async def for_project(conn, *, project_id: str) -> list[tuple[AttemptRow, str]]:
    """Every attempt on one project's cards, each paired with its card's
    **key** (docs/08 Costs: the dashboard's reads, KBN-90).

    The join is the `for_actor_in_project` shape without the actor filter:
    the row set is scoped by the card's project like every query on this
    board (docs/09), and the dashboard's scan names a damaged row's card by
    key — the vocabulary a caller can act on (docs/06). Ordered by
    `started_at`: the row's life order, stable across reads.
    """

    stmt = (
        select(ATTEMPTS, CARDS.c.key)
        .select_from(ATTEMPTS)
        .join(CARDS, CARDS.c.id == ATTEMPTS.c.card_id)
        .where(CARDS.c.project_id == project_id)
        .order_by(ATTEMPTS.c.started_at)
    )
    rows: list[tuple[AttemptRow, str]] = []
    for hit in await conn.execute(stmt):
        data = hit._asdict()
        card_key = str(data.pop("key"))
        rows.append((AttemptRow(**data), card_key))
    return rows


async def insert_attempt(
    conn,
    *,
    card_id: str,
    actor_id: str,
    stage_from: str,
    lease_expires_at: str,
) -> AttemptRow:
    row = AttemptRow(
        id=new_ulid(),
        card_id=card_id,
        actor_id=actor_id,
        stage_from=stage_from,
        status="leased",
        lease_expires_at=lease_expires_at,
        started_at=now_text(),
    )
    await conn.execute(
        insert(ATTEMPTS).values(
            id=row.id,
            card_id=row.card_id,
            actor_id=row.actor_id,
            stage_from=row.stage_from,
            status=row.status,
            lease_expires_at=row.lease_expires_at,
            started_at=row.started_at,
        )
    )
    return row


async def refresh_lease(
    conn,
    *,
    attempt_id: str,
    lease_expires_at: str,
    heartbeat_at: str | None = None,
) -> None:
    fields: dict = {"lease_expires_at": lease_expires_at}
    if heartbeat_at is not None:
        fields["heartbeat_at"] = heartbeat_at
    await conn.execute(update(ATTEMPTS).where(ATTEMPTS.c.id == attempt_id).values(**fields))


async def close(
    conn,
    *,
    attempt_id: str,
    status: str,
    fields: dict | None = None,
) -> None:
    """Close the row's life; `ended_at` always moves with it (docs/03-notes)."""

    await conn.execute(
        update(ATTEMPTS)
        .where(ATTEMPTS.c.id == attempt_id)
        .values(status=status, ended_at=now_text(), **(fields or {}))
    )
