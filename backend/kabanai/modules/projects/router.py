"""Thin REST transport for the `projects` module (docs/06, docs/09 boundary).

A route resolves the presented token, opens one connection and calls the service
that owns the rule; it holds no policy of its own and never catches a `Rejected`
— the app-level handler in `main.py` renders refusals in the docs/06 shape, so a
route cannot soften a check.

Read-only at M0/M1 (docs/06 amendment): GET is all this
surface offers. Writes stay on the CLI (a human, locally) and on MCP (an agent,
by token); the web UI's login path is M5's door (docs/08 Auth, shaped by
KBN-96) — M3 landed the page without it, behind the pasted bearer — and this
router's surface stays GET-only: the page's project reads need no write door.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header

from ...core.db import readonly
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate
from ..projects.service import all_projects, find_project, project_id, resolve

router = APIRouter(tags=["projects"])


@router.get("/projects")
async def board_projects(authorization: str = Header(...)) -> list[dict[str, Any]]:
    """Every project on the board; reference data, so any valid token may read it."""

    async with readonly() as conn:
        await authenticate(conn, presentation=bearer_presentation(authorization))
        rows = await all_projects(conn)
        return [row.model_dump(mode="json") for row in rows]


@router.get("/projects/{ref}")
async def one_project(ref: str, authorization: str = Header(...)) -> dict[str, Any]:
    async with readonly() as conn:
        await authenticate(conn, presentation=bearer_presentation(authorization))
        return (await find_project(conn, ref)).model_dump(mode="json")


@router.get("/projects/{ref}/settings")
async def project_settings_of(ref: str, authorization: str = Header(...)) -> dict[str, Any]:
    """The deep-merged settings a project actually runs under (docs/09 chain)."""

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate(conn, presentation=bearer_presentation(authorization), project_id=scope)
        return (await resolve(conn, ref)).model_dump(mode="json")
