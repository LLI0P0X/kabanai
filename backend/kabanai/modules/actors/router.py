"""Thin REST transport for the `actors` module (docs/06, docs/09 boundary).

One thing is read here: who a token presents (docs/06 `whoami`). Registering
humans/agents and minting tokens are CLI and MCP writes — at M0/M1 the web UI has
no login path of its own (docs/06 amendment), so this router writes nothing.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header

from ...core.db import readonly
from ...core.tokens import bearer_presentation
from ..actors.service import present

router = APIRouter(tags=["actors"])


@router.get("/whoami")
async def whoami(authorization: str = Header(...)) -> dict[str, Any]:
    """The actor a presented token presents; scope and expiry are checked by the service.

    Answered by `actors.service.present` — the same call the MCP `whoami` tool makes, so
    the two doors cannot drift apart (docs/06: one place, not two guesses).
    """

    async with readonly() as conn:
        return await present(conn, presentation=bearer_presentation(authorization))
