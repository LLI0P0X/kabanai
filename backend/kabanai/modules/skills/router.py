"""Thin REST transport for the `skills` module (docs/06, docs/09 boundary).

The library's write doors (docs/08 Skills — the markdown editor's writes;
KBN-87): `POST /projects/{ref}/skills` creates, `PUT /projects/{ref}/skills/
{name}` updates. Writes are REST-only by the card's recorded reading — agents
do not write skills and docs/06 names no skill write verb; the read is the
MCP tool `get_skills`. A door authenticates the bearer through the same
`authenticate` scoped by the project, opens the same `transaction` the MCP
handler opens, calls the same service function with the resolved actor id,
and lets a refusal propagate to the app's 403 renderer unchanged (docs/06,
Two doors one service layer, M3 amendment). The role gate, the duplicate
`CONFLICT` and the version increment are `skills.service`'s — the door holds
no rule of its own.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header
from pydantic import BaseModel, ConfigDict

from ...core.db import transaction
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate
from ..projects.service import find_project
from .service import create as create_skill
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


@router.post("/projects/{ref}/skills")
async def create_skill_route(
    ref: str, ask: SkillCreateAsk, authorization: str = Header(...)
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
        actor = await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=project.id
        )
        row = await create_skill(
            conn, project_ref=ref, name=ask.name, content=ask.content, actor_id=actor.id
        )
        return {"name": row.name, "version": row.version, "sha": row.sha}


@router.put("/projects/{ref}/skills/{name}")
async def update_skill_route(
    ref: str, name: str, ask: SkillUpdateAsk, authorization: str = Header(...)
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
        actor = await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=project.id
        )
        row = await update_skill(
            conn, project_ref=ref, name=name, content=ask.content, actor_id=actor.id
        )
        return {"name": row.name, "version": row.version, "sha": row.sha}