"""Thin REST transport for the `skills` module (docs/06, docs/09 boundary).

The library's write doors (docs/08 Skills — the markdown editor's writes;
KBN-87): `POST /projects/{ref}/skills` creates, `PUT /projects/{ref}/skills/
{name}` updates. Writes are REST-only by the card's recorded reading — agents
do not write skills and docs/06 names no skill write verb. The read answers at
both doors (KBN-88's amendment to docs/06): the MCP tool `get_skills` and the
REST sibling `GET /projects/{ref}/skills`, the Skills page's list read — the
sibling answering from the same `skills.service.read` call in the tool's field
set, bare (the registry precedent `GET /projects/{ref}/agents`), with no role
gate (registry and board reads carry none). A door authenticates through
`actors.service.authenticate_ui` — the session cookie first, the pasted bearer
after (docs/08 Auth, KBN-96) — scoped by the project, opens the same
`transaction` the MCP handler opens (a `readonly` connection for the read),
calls the same service function with the resolved actor id, and lets a refusal
propagate to the app's 403 renderer unchanged (docs/06, Two doors one service
layer, M3 amendment). The role gate, the duplicate `CONFLICT` and the version
increment are `skills.service`'s — the door holds no rule of its own.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict

from ...core.db import readonly, transaction
from ...core.session import SESSION_COOKIE
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate_ui
from ..projects.service import find_project
from .service import create as create_skill
from .service import public_fields
from .service import read as read_library
from .service import update as update_skill

router = APIRouter(tags=["skills"])


class SkillCreateAsk(BaseModel):
    """The create form's body: the skill's name and its SKILL.md content.

    The outer kind only — the duplicate-name `CONFLICT` and the role gate are
    `skills.service.create`'s.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    content: str


class SkillUpdateAsk(BaseModel):
    """The update form's body: the new content; the name is the URL's."""

    model_config = ConfigDict(extra="forbid")

    content: str


@router.get("/projects/{ref}/skills")
async def list_skills_route(
    ref: str, request: Request, authorization: str = Header(default="")
) -> list[dict[str, Any]]:
    """The library's read at the REST sibling (docs/06 `get_skills`, KBN-88).

    The Skills page's list read: the same `skills.service.read` call the MCP
    tool answers from, the rows forwarded through `skills.service.public_fields`
    (the one field-set builder, KBN-54's rule — no transport-built view), and
    the answer is the tool's rows bare (the registry precedent's shape). The
    project is resolved first, so an unknown project answers `UNKNOWN_PROJECT`
    naming the project rather than an empty library for a typo; the bearer
    authenticates scoped by it and the read carries no role gate — the registry
    and board reads carry none, and docs/06's row has agents reading the
    library. The wrapper's sync duty compares the row's `sha` (docs/05 duty 2),
    the value this route displays (KBN-88's cross-reference leg).
    """

    async with readonly() as conn:
        project = await find_project(conn, ref)
        await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=project.id,
        )
        rows = await read_library(conn, project_ref=ref)
        return [public_fields(row) for row in rows]


@router.post("/projects/{ref}/skills")
async def create_skill_route(
    ref: str, ask: SkillCreateAsk, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The skills library's create at the human door (docs/08 Skills).

    The project is resolved first (an unknown project answers
    `UNKNOWN_PROJECT`, the cards router's shape for a card it cannot find),
    then the bearer authenticates scoped by it. Every rule — the role gate,
    the duplicate `CONFLICT`, version 1, the sha — is `skills.service.create`'s,
    in the one transaction this door opens, so nothing of a refused create
    lands. The answer is the row's compact body: `{name, version, sha}`.
    """

    async with transaction() as conn:
        project = await find_project(conn, ref)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=project.id,
        )
        row = await create_skill(
            conn, project_ref=ref, name=ask.name, content=ask.content, actor_id=actor.id
        )
        return {"name": row.name, "version": row.version, "sha": row.sha}


@router.put("/projects/{ref}/skills/{name}")
async def update_skill_route(
    ref: str,
    name: str,
    ask: SkillUpdateAsk,
    request: Request,
    authorization: str = Header(default=""),
) -> dict[str, Any]:
    """The skills library's update at the human door (docs/08 Skills).

    The same shape as the create: project first, bearer scoped by it, every
    rule `skills.service.update`'s — the role gate, the missing-name
    `CONFLICT`, the version increment, the sha of the new content — in the one
    transaction this door opens, so nothing of a refused update lands and the
    stored row stays byte-identical. The answer is the same compact body:
    `{name, version, sha}`.
    """

    async with transaction() as conn:
        project = await find_project(conn, ref)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=project.id,
        )
        row = await update_skill(
            conn, project_ref=ref, name=name, content=ask.content, actor_id=actor.id
        )
        return {"name": row.name, "version": row.version, "sha": row.sha}