"""Thin REST transport for the `actors` module (docs/06, docs/09 boundary).

Two things are read here: who a token presents (docs/06 `whoami`) and the
agents one project's board carries (docs/08 Agents: Registry, KBN-86 — the
read-side extension through the service layer of the module that owns the
`agents` table). Registering humans/agents and minting tokens are CLI and MCP
writes — at M0/M1 the web UI has no login path of its own (docs/06 amendment),
so this router writes nothing.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header

from ...core.db import readonly
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate, present, registry
from ..projects.service import project_id

router = APIRouter(tags=["actors"])


@router.get("/whoami")
async def whoami(authorization: str = Header(...)) -> dict[str, Any]:
    """The actor a presented token presents; scope and expiry are checked by the service.

    Answered by `actors.service.present` — the same call the MCP `whoami` tool makes, so
    the two doors cannot drift apart (docs/06: one place, not two guesses).
    """

    async with readonly() as conn:
        return await present(conn, presentation=bearer_presentation(authorization))


@router.get("/projects/{ref}/agents")
async def agent_registry(ref: str, authorization: str = Header(...)) -> list[dict[str, Any]]:
    """The agents one project's board carries (docs/08 Agents: Registry).

    Answered by `actors.service.registry` — the read-side extension through
    the service layer of the module that owns the `agents` table (KBN-86).
    The bearer authenticates through the same `authenticate` scoped by the
    project (the KBN-83/85 pattern): a token that does not reach the project
    is refused `SCOPE_DENIED` unchanged, and the route holds no rule of its
    own — a refusal rides the app's 403 renderer.
    """

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=scope
        )
        return await registry(conn, project_id=scope)
