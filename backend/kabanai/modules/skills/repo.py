"""SQL for `skills` (docs/09: repo.py owns the SQL, no rules here).

One table, two readers and one writer's pair: the sync duty's read
(`rows_for` — shared rows and the project's own), the duplicate guard's
lookup (`find`), and the versioned write (`insert_skill`, `write_content`).
Every query is scoped by the row it answers; none orders by anything the
duty re-derives from `project_id` beyond a deterministic name order.
"""

from __future__ import annotations

from sqlalchemy import insert, select, update

from ...core.ulid import new_ulid
from .models import SKILLS, SkillRow


async def find(conn, *, project_id: str, name: str) -> SkillRow | None:
    """The project's own row for one name — `UNIQUE (project_id, name)` makes
    it the at-most-one answer the create guard and the update target both need.
    """

    hit = (
        await conn.execute(
            select(SKILLS).where(
                SKILLS.c.project_id == project_id, SKILLS.c.name == name
            )
        )
    ).first()
    if hit is None:
        return None
    return SkillRow(**hit._asdict())


async def rows_for(conn, *, project_id: str) -> list[SkillRow]:
    """The project's library: shared rows (`project_id` NULL) and its own.

    Ordered by name so the answer is deterministic; the duty re-orders from
    each row's `project_id` (shared first, the project's own last — last-wins,
    KBN-78), so this order is the read's own, not the sync's.
    """

    stmt = (
        select(SKILLS)
        .where((SKILLS.c.project_id.is_(None)) | (SKILLS.c.project_id == project_id))
        .order_by(SKILLS.c.name)
    )
    return [SkillRow(**hit._asdict()) for hit in await conn.execute(stmt)]


async def insert_skill(
    conn,
    *,
    project_id: str | None,
    name: str,
    version: int,
    content: str,
    sha: str,
) -> SkillRow:
    row = SkillRow(
        id=new_ulid(),
        project_id=project_id,
        name=name,
        version=version,
        content=content,
        sha=sha,
    )
    await conn.execute(
        insert(SKILLS).values(
            id=row.id,
            project_id=row.project_id,
            name=row.name,
            version=row.version,
            content=row.content,
            sha=row.sha,
        )
    )
    return row


async def write_content(
    conn,
    *,
    project_id: str,
    name: str,
    version: int,
    content: str,
    sha: str,
) -> None:
    """Land one accepted update: the content, its sha and the incremented version
    move together — the row has no timestamps of its own (docs/03).
    """

    await conn.execute(
        update(SKILLS)
        .where(SKILLS.c.project_id == project_id, SKILLS.c.name == name)
        .values(version=version, content=content, sha=sha)
    )