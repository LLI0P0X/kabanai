"""Thin REST transport for the `cards` module (docs/06, docs/09 boundary).

The web UI reads the board here, and since KBN-83 the three verbs docs/08 names
as human card actions write through this router too: the drag between columns
(`move_stage`), the flag ask (`flag_card`) and the subtask mint
(`create_subtask`). A door holds no rule of its own — the page's doors
authenticate through `actors.service.authenticate_ui`, the session cookie first
and the pasted bearer after (docs/08 Auth, KBN-96), scoped by the project the
card lives in — opens the same `transaction` the MCP handler opens, and calls
the same service function with the resolved actor id, so the same validation
answers whichever door carries the ask and a refusal propagates to the app's one
403 renderer with the service's own code unchanged (docs/06, Two doors one
service layer, M3 amendment). The comments read is not a door of the page (the
Activity tab reads the project feed, KBN-84) and stays bearer-only; the rest of
the surface stays read-only.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict

from ...core.db import readonly, transaction
from ...core.session import SESSION_COOKIE
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate, authenticate_ui
from ..projects.service import project_id as project_scope
from .service import board_rows, comments, find_card, flag
from .service import create_subtask as mint_subtask
from .service import move as move_card

router = APIRouter(tags=["cards"])


class MoveAsk(BaseModel):
    """The `move_stage` ask's body: the tool's two arguments, the card being the
    path. The outer kind only — what a stage or a reason must *be* is the state
    machine's and the cap's, and they live in `cards.service.move`."""

    model_config = ConfigDict(extra="forbid")

    to: str
    reason: str


class FlagAsk(BaseModel):
    """The `flag_card` ask's body: `set` and `clear`, both optional. The inner
    grammar (the closed flag set, the boolean and risk kinds, the `blocked_by`
    routing) is `cards.service.flag`'s, exactly as the MCP tool's is."""

    model_config = ConfigDict(extra="forbid")

    set: dict | None = None
    clear: list[str] | None = None


class SubtaskAsk(BaseModel):
    """The `create_subtask` ask's body: the tool's arguments spelled as docs/06
    spells them, `parent_key` being the path. The caps, the list-shape guard and
    the level gate are `cards.service.create_subtask`'s."""

    model_config = ConfigDict(extra="forbid")

    title_en: str
    description_en: str
    priority: int
    domain: str
    acceptance: list[dict] | None = None


@router.get("/projects/{ref}/cards")
async def board_cards(
    ref: str,
    request: Request,
    authorization: str = Header(default=""),
    stage: str | None = None,
) -> list[dict[str, Any]]:
    """Cards of one project, optionally narrowed to a stage (docs/04 stages).

    The board page's read (docs/08 Board): the rows plus the live-board
    extensions — the blocker count, the live lease, the branch-staleness badge,
    the translation state — computed by `cards.service.board_rows`, the one
    service call the page goes through. The extension **extends this
    projection** and is not a sibling route (KBN-82's recorded shape: the page's
    route is pinned by `tests/test_ui_skeleton.py`, and docs/08 names one board
    surface). The page's door: the session cookie first, the pasted bearer
    after (`authenticate_ui`, docs/08 Auth, KBN-96).
    """

    async with readonly() as conn:
        scope = await project_scope(conn, ref)
        who = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        return await board_rows(conn, project_ref=ref, stage=stage, viewer=who)


@router.get("/cards/{key}")
async def one_card(
    key: str, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    async with readonly() as conn:
        card = await find_card(conn, key)
        await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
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


@router.post("/cards/{key}/move")
async def move_stage(
    key: str, ask: MoveAsk, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The drag between columns (docs/08 Board): `move_stage` at the human door.

    The state machine, the level gates, the lease ownership of the entry and the
    exit, the `review_queue` and `done` gates and the reason cap are all
    `cards.service.move`'s — the same call the MCP tool makes — in the one
    transaction this door opens, so nothing of a refused move lands and a
    refusal rides the app's 403 renderer with the service's own code, `legal`
    set and details unchanged. The answer is the tool's own compact body:
    `{key, stage}`.
    """

    async with transaction() as conn:
        card = await find_card(conn, key)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        moved = await move_card(
            conn, card_ref=key, actor_id=actor.id, to_stage=ask.to, reason=ask.reason
        )
        return {"key": moved.key, "stage": moved.stage}


@router.post("/cards/{key}/flag")
async def flag_card(
    key: str, ask: FlagAsk, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The flag ask at the human door (docs/08 Card detail: flag/unflag
    `needs_human`).

    Every guard is `cards.service.flag`'s — the empty ask, the closed flag set,
    the boolean and risk kinds, the human-only clearing of `needs_human`, the
    damaged-column consult, the `blocked_by` routing to a link — in the one
    transaction this door opens. The answer is the tool's own: `{key, flags}`,
    the flags column parsed back, so the two doors' success bodies compare
    verbatim for one ask.
    """

    async with transaction() as conn:
        card = await find_card(conn, key)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        flagged = await flag(
            conn, card_ref=key, actor_id=actor.id, set=ask.set, clear=ask.clear
        )
        return {"key": flagged.key, "flags": json.loads(flagged.flags)}


@router.post("/cards/{key}/subtasks")
async def create_subtask(
    key: str, ask: SubtaskAsk, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The subtask mint at the human door (docs/08 Card detail: split into
    subtasks).

    The level gate, the stage inheritance, the caps and the pre-mint list guard
    are `cards.service.create_subtask`'s — the same call the MCP tool makes — in
    the one transaction this door opens, so a refused child writes nothing and
    consumes no card number. The answer is the tool's own: `{key, stage}`.
    """

    async with transaction() as conn:
        card = await find_card(conn, key)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        row = await mint_subtask(
            conn,
            parent_ref=key,
            actor_id=actor.id,
            title=ask.title_en,
            description=ask.description_en,
            acceptance=ask.acceptance,
            priority=ask.priority,
            domain=ask.domain,
        )
        return {"key": row.key, "stage": row.stage}
