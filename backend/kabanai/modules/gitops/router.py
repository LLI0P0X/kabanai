"""Thin REST transport for the `gitops` module (docs/06, docs/09 boundary).

The ledger is read here; it is written by `link` and `report` on the CLI and over
MCP. Nothing in this module runs git (task.md §1): the ledger holds branch state
as reported by whoever worked on the card.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header

from ...core.db import readonly
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate
from ..cards.service import find_card
from .service import ledger

router = APIRouter(tags=["gitops"])


@router.get("/cards/{key}/branches")
async def card_branches(key: str, authorization: str = Header(...)) -> list[dict[str, Any]]:
    """The branch ledger of a card (docs/07): stacked base chains, reported state."""

    async with readonly() as conn:
        card = await find_card(conn, key)
        await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=card.project_id
        )
        rows = await ledger(conn, card_ref=key)
        return [row.model_dump(mode="json") for row in rows]
