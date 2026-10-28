"""Thin REST transport for the `attempts` module (docs/06, docs/09 boundary).

Archaeology only at M0/M1: the web UI reads attempt history, claims and closes
belong to the CLI and to MCP. Lease rules live in `attempts.service`; a route
here asks that module and renders whatever it returns.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header

from ...core.db import readonly
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate
from ..cards.service import find_card
from .service import find_attempt, history

router = APIRouter(tags=["attempts"])


@router.get("/cards/{key}/attempts")
async def card_attempts(
    key: str,
    authorization: str = Header(...),
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Attempt history of a card, newest first (docs/02 debrief archaeology)."""

    async with readonly() as conn:
        card = await find_card(conn, key)
        await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=card.project_id
        )
        rows = await history(conn, card_ref=key, limit=limit)
        return [row.model_dump(mode="json") for row in rows]


@router.get("/attempts/{ref}")
async def one_attempt(ref: str, authorization: str = Header(...)) -> dict[str, Any]:
    """One attempt by id; the owning card decides which token may read it."""

    async with readonly() as conn:
        attempt = await find_attempt(conn, ref)
        card = await find_card(conn, attempt.card_id)
        await authenticate(
            conn,
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        return attempt.model_dump(mode="json")
