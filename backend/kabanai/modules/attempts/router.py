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
from .service import find_attempt, history_items

router = APIRouter(tags=["attempts"])


@router.get("/cards/{key}/attempts")
async def card_attempts(
    key: str,
    authorization: str = Header(...),
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Attempt history of a card, newest first (docs/02 debrief archaeology).

    The same item every door that answers the history answers:
    `attempts.service.history_items` builds one caller-facing item per attempt
    (docs/06 `get_attempts`, KBN-54), and this route forwards it untouched — no view of
    its own. The whole-row dump this route used to answer carried columns no projection
    shows; the KBN-54 ruling amended that. The scan's refusal propagates as this route's
    own 403 (06-conventions, KBN-60).
    """

    async with readonly() as conn:
        card = await find_card(conn, key)
        await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=card.project_id
        )
        return await history_items(conn, card_ref=key, limit=limit)


@router.get("/attempts/{ref}")
async def one_attempt(ref: str, authorization: str = Header(...)) -> dict[str, Any]:
    """One attempt by id; the owning card decides which token may read it.

    Not a door of the attempt *history* (docs/06 `get_attempts`, KBN-54): this route
    answers the stored row as it stands — the archaeology of one row by id, not of a
    card's history — so it keeps the whole-row dump, columns and all. The recorded
    reading and its reasons live in the KBN-54 card comment.
    """

    async with readonly() as conn:
        attempt = await find_attempt(conn, ref)
        card = await find_card(conn, attempt.card_id)
        await authenticate(
            conn,
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        return attempt.model_dump(mode="json")
