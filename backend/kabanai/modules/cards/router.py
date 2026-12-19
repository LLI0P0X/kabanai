"""Thin REST transport for the `cards` module (docs/06, docs/09 boundary).

Read-only at M0/M1 (docs/06 amendment): the web UI reads the board, the CLI and
MCP write it. A card is scoped to the project it lives in, so the token check
runs against that project — the rule lives in `actors.service.authenticate`, the
route only hands it the project the card belongs to.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header

from ...core.db import readonly
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate
from ..projects.service import project_id as project_scope
from .service import board_rows, comments, find_card

router = APIRouter(tags=["cards"])


@router.get("/projects/{ref}/cards")
async def board_cards(
    ref: str,
    authorization: str = Header(...),
    stage: str | None = None,
) -> list[dict[str, Any]]:
    """Cards of one project, optionally narrowed to a stage (docs/04 stages).

    The board page's read (docs/08 Board): the rows plus the live-board
    extensions — the blocker count, the live lease, the branch-staleness badge,
    the translation state — computed by `cards.service.board_rows`, the one
    service call the page goes through. The extension **extends this
    projection** and is not a sibling route (KBN-82's recorded shape: the page's
    route is pinned by `tests/test_ui_skeleton.py`, and docs/08 names one board
    surface).
    """

    async with readonly() as conn:
        scope = await project_scope(conn, ref)
        who = await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=scope
        )
        return await board_rows(conn, project_ref=ref, stage=stage, viewer=who)


@router.get("/cards/{key}")
async def one_card(key: str, authorization: str = Header(...)) -> dict[str, Any]:
    async with readonly() as conn:
        card = await find_card(conn, key)
        await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=card.project_id
        )
        return card.model_dump(mode="json")


@router.get("/cards/{key}/comments")
async def card_comments(
    key: str,
    authorization: str = Header(...),
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Comments of a card, newest first (docs/06 `get_comments`)."""

    async with readonly() as conn:
        card = await find_card(conn, key)
        await authenticate(
            conn, presentation=bearer_presentation(authorization), project_id=card.project_id
        )
        return await comments(conn, card_ref=key, limit=limit)
