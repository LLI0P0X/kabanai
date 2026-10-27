"""SQL for `workspaces` and `projects` (docs/09: repo.py owns the SQL)."""

from __future__ import annotations

import json

from sqlalchemy import delete, insert, select, update

from ...core.dtime import now_text
from ...core.ulid import new_ulid
from .models import PROJECTS, WORKSPACES, ProjectRow, WorkspaceRow


async def insert_workspace(conn, name: str) -> WorkspaceRow:
    row = WorkspaceRow(id=new_ulid(), name=name)
    await conn.execute(insert(WORKSPACES).values(id=row.id, name=row.name))
    return row


async def find_workspace(conn, workspace_id: str) -> WorkspaceRow | None:
    found = await conn.execute(select(WORKSPACES).where(WORKSPACES.c.id == workspace_id))
    hit = found.first()
    if hit is None:
        return None
    return WorkspaceRow(id=hit.id, name=hit.name)


async def find(conn, ref: str) -> ProjectRow | None:
    """A project by id or by name (docs/04: humans address projects by name)."""

    found = await conn.execute(
        select(PROJECTS).where((PROJECTS.c.id == ref) | (PROJECTS.c.name == ref))
    )
    hit = found.first()
    if hit is None:
        return None
    return ProjectRow(**hit._asdict())


async def list_projects(conn) -> list[ProjectRow]:
    found = await conn.execute(select(PROJECTS).order_by(PROJECTS.c.created_at))
    return [ProjectRow(**hit._asdict()) for hit in found]


async def insert_project(
    conn,
    *,
    workspace_id: str,
    name: str,
    prefix: str,
    settings: dict,
) -> ProjectRow:
    row = ProjectRow(
        id=new_ulid(),
        workspace_id=workspace_id,
        name=name,
        prefix=prefix,
        card_seq=0,
        settings=json.dumps(settings, ensure_ascii=False, sort_keys=True),
        created_at=now_text(),
    )
    await conn.execute(
        insert(PROJECTS).values(
            id=row.id,
            workspace_id=row.workspace_id,
            name=row.name,
            prefix=row.prefix,
            card_seq=row.card_seq,
            settings=row.settings,
            created_at=row.created_at,
        )
    )
    return row


async def bump_card_seq(conn, project_id: str) -> int:
    """`card_seq + 1` then read back, inside the caller's transaction (docs/03)."""

    await conn.execute(
        update(PROJECTS).where(PROJECTS.c.id == project_id).values(card_seq=PROJECTS.c.card_seq + 1)
    )
    found = await conn.execute(select(PROJECTS.c.card_seq).where(PROJECTS.c.id == project_id))
    return (found.first())[0]


async def write_settings(conn, project_id: str, settings_json: str) -> None:
    await conn.execute(
        update(PROJECTS).where(PROJECTS.c.id == project_id).values(settings=settings_json)
    )


async def drop(conn, project_id: str) -> None:
    await conn.execute(delete(PROJECTS).where(PROJECTS.c.id == project_id))
