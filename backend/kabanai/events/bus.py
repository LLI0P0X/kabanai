"""The event bus: the only writer of the `events` table (docs/03, docs/09).

Every mutation in any module publishes through here, inside the caller's
transaction, so the audit row lands with the rows it describes. The bus also
holds in-process subscribers (SSE today; a Redis Streams / NATS adapter later).

Event ids are allocated inside the same transaction as `MAX(id) + 1`. SQLite
`AUTOINCREMENT` only guarantees uniqueness and monotonicity; the bus is the
single writer of the table, so the cursor consumers rely on (`events.id`,
docs/03) is stable and gap-free.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Column, Integer, String, Table, func, insert, select

from ..core.dtime import now_text
from ..core.schema import schema_metadata
from .types import EVENT_OWNERS, EVENT_PAYLOADS

EVENTS_TABLE = Table(
    "events",
    schema_metadata(),
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("project_id", String, nullable=False),
    Column("type", String, nullable=False),
    Column("card_id", String, nullable=True),
    Column("attempt_id", String, nullable=True),
    Column("actor_id", String, nullable=True),
    Column("payload", String, nullable=False),
    Column("created_at", String, nullable=False),
)


class EventRow(BaseModel):
    """One audit/feed row; `payload` is the parsed form of the TEXT column."""

    id: int
    project_id: str
    type: str
    card_id: str | None = None
    attempt_id: str | None = None
    actor_id: str | None = None
    payload: dict[str, Any] = {}
    created_at: str = ""


def _from_row(found: Any) -> EventRow:
    fields: dict[str, Any] = found._asdict()
    fields["payload"] = json.loads(fields["payload"])
    return EventRow(**fields)


async def next_event_id(conn: Any) -> int:
    """Id for the next row; exact because the bus is the only writer."""

    highest = (await conn.execute(select(func.max(EVENTS_TABLE.c.id)))).first()
    return (highest[0] or 0) + 1


async def publish(
    conn: Any,
    *,
    module: str,
    type: str,
    project_id: str,
    card_id: str | None = None,
    attempt_id: str | None = None,
    actor_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> EventRow:
    """Validate the typed payload, write the row, notify subscribers."""

    owner = EVENT_OWNERS.get(type)
    if owner != module:
        raise ValueError(f"event {type} belongs to module {owner}, not {module}")
    fields = EVENT_PAYLOADS[type].model_validate(dict(payload or {}))
    row = EventRow(
        id=await next_event_id(conn),
        project_id=project_id,
        type=type,
        card_id=card_id,
        attempt_id=attempt_id,
        actor_id=actor_id,
        payload=fields.model_dump(),
        created_at=now_text(),
    )
    await conn.execute(
        insert(EVENTS_TABLE).values(
            id=row.id,
            project_id=row.project_id,
            type=row.type,
            card_id=row.card_id,
            attempt_id=row.attempt_id,
            actor_id=row.actor_id,
            payload=json.dumps(row.payload, ensure_ascii=False, sort_keys=True),
            created_at=row.created_at,
        )
    )
    for scope, queue in _SUBSCRIBERS:
        if scope is None or scope == row.project_id:
            queue.put_nowait(row)
    return row


async def feed(
    conn: Any,
    *,
    project_id: str | None = None,
    card_id: str | None = None,
    attempt_id: str | None = None,
    type_in: set[str] | None = None,
    after: int = 0,
    limit: int | None = None,
) -> list[EventRow]:
    """Rows after a cursor, oldest first; the cursor is `events.id`.

    Filters mirror the two event indexes of docs/03 (`idx_events_project`,
    `idx_events_card`), so narrowing a feed is an indexed query, not a scan.
    """

    stmt = select(EVENTS_TABLE).where(EVENTS_TABLE.c.id > after)
    if project_id is not None:
        stmt = stmt.where(EVENTS_TABLE.c.project_id == project_id)
    if card_id is not None:
        stmt = stmt.where(EVENTS_TABLE.c.card_id == card_id)
    if attempt_id is not None:
        stmt = stmt.where(EVENTS_TABLE.c.attempt_id == attempt_id)
    if type_in is not None:
        stmt = stmt.where(EVENTS_TABLE.c.type.in_(sorted(type_in)))
    stmt = stmt.order_by(EVENTS_TABLE.c.id)
    if limit is not None:
        stmt = stmt.limit(limit)
    return [_from_row(found) for found in await conn.execute(stmt)]


_SUBSCRIBERS: list[tuple[str | None, asyncio.Queue[EventRow]]] = []


def subscribe(project_id: str | None = None) -> asyncio.Queue[EventRow]:
    """In-process subscriber; `None` watches every project."""

    queue: asyncio.Queue[EventRow] = asyncio.Queue()
    _SUBSCRIBERS.append((project_id, queue))
    return queue


def unsubscribe(queue: asyncio.Queue[EventRow]) -> None:
    _SUBSCRIBERS[:] = [entry for entry in _SUBSCRIBERS if entry[1] is not queue]
