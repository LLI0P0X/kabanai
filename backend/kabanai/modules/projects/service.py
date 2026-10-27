"""Rules for workspaces and projects (docs/03, docs/09-config).

`events.project_id` is NOT NULL (docs/03), so every event needs a project
context. A workspace created while the first project of a fresh board is being
created is recorded under that project, inside the same transaction — the only
order that satisfies the `projects -> workspaces` FK and the audit rule at once
(docs/03 amendment records this).
"""

from __future__ import annotations

import json

from ...core.config import ProjectSettings, resolve_project_settings
from ...core.errors import CONFLICT, UNKNOWN_PROJECT, reject
from ...events.bus import publish
from .events import MODULE
from .models import ProjectRow, WorkspaceRow
from .repo import (
    bump_card_seq,
    find,
    find_workspace,
    insert_project,
    insert_workspace,
    list_projects,
    write_settings,
)

DEFAULT_WORKSPACE = "default"


async def find_project(conn, ref: str) -> ProjectRow:
    found = await find(conn, ref)
    if found is None:
        raise reject(UNKNOWN_PROJECT, f"no project {ref}")
    return found


async def project_id(conn, ref: str) -> str:
    """Transports address projects by name or id; services take ids."""

    return (await find_project(conn, ref)).id


async def all_projects(conn) -> list[ProjectRow]:
    return await list_projects(conn)


async def ensure_workspace(conn, name: str | None) -> tuple[WorkspaceRow, bool]:
    """The default workspace exists on demand; names are not unique (docs/03)."""

    wanted = name or DEFAULT_WORKSPACE
    existing = await find_workspace(conn, wanted)
    if existing is not None:
        return existing, False
    return await insert_workspace(conn, wanted), True


async def create_project(
    conn,
    *,
    name: str,
    prefix: str,
    actor_id: str | None = None,
    workspace: str | None = None,
    settings: dict | None = None,
) -> ProjectRow:
    """Prefixes are unique (docs/03): a repeat is refused, never reused."""

    taken = await find(conn, prefix)
    if taken is not None and taken.prefix == prefix:
        raise reject(CONFLICT, f"prefix {prefix} already belongs to project {taken.name}")
    workspace_row, created = await ensure_workspace(conn, workspace)
    project = await insert_project(
        conn,
        workspace_id=workspace_row.id,
        name=name,
        prefix=prefix,
        settings=settings or {},
    )
    if created:
        await publish(
            conn,
            module=MODULE,
            type="workspace.created",
            project_id=project.id,
            actor_id=actor_id,
            payload={"name": workspace_row.name},
        )
    await publish(
        conn,
        module=MODULE,
        type="project.created",
        project_id=project.id,
        actor_id=actor_id,
        payload={"name": name, "prefix": prefix},
    )
    return project


async def set_settings(conn, *, project_ref: str, settings: dict, actor_id: str) -> ProjectRow:
    """Per-project overrides; the merged view is `resolve` (docs/09-config)."""

    project = await find_project(conn, project_ref)
    await write_settings(conn, project.id, json.dumps(settings, ensure_ascii=False, sort_keys=True))
    await publish(
        conn,
        module=MODULE,
        type="project.settings_updated",
        project_id=project.id,
        actor_id=actor_id,
        payload={"keys": sorted(settings)},
    )
    return await find_project(conn, project.id)


async def resolve(conn, ref: str) -> ProjectSettings:
    """The deep-merged settings a card in this project sees (docs/09 chain)."""

    project = await find_project(conn, ref)
    return resolve_project_settings(json.loads(project.settings))


async def next_card_number(conn, *, project_id: str) -> int:
    """`card_seq + 1` and read back, called by `cards` inside its own transaction."""

    return await bump_card_seq(conn, project_id)
