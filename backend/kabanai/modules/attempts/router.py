"""Thin REST transport for the `attempts` module (docs/06, docs/09 boundary).

The web UI reads attempt history here, and since KBN-83 the human claim
(`claim_task`, docs/08 Card detail: "claim (human lease)") rides this router
too — the card names five verbs, and of this module's the claim is the one the
human door carries; closes and debriefs stay the CLI's and MCP's. Since KBN-86
the per-agent stats (docs/08 Agents: "Per-agent stats") ride it too — the stats
read the `attempts` table this module owns. Since KBN-90 the costs dashboard's
single door (docs/08 Costs, `GET /projects/{ref}/costs`) rides it too — the
dashboard reads the `attempts.usage` column this module owns. Lease rules live
in `attempts.service`; the page's doors here authenticate through
`actors.service.authenticate_ui` — the session cookie first, the pasted bearer
after (docs/08 Auth, KBN-96) — scoped by the card's project, open the same
`transaction` the MCP handler opens, call the same service function with the
resolved actor id, and let a refusal propagate to the app's 403 renderer
unchanged (docs/06, Two doors one service layer, M3 amendment). The single
attempt read is not a door of the page and stays bearer-only.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request

from ...core.db import readonly, transaction
from ...core.session import SESSION_COOKIE
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate, authenticate_ui
from ..cards.service import find_card
from ..projects.service import project_id
from .service import agent_stats, claim, cost_dashboard, find_attempt, history_items

router = APIRouter(tags=["attempts"])


@router.get("/cards/{key}/attempts")
async def card_attempts(
    key: str,
    request: Request,
    authorization: str = Header(default=""),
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
        await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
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


@router.post("/cards/{key}/claim")
async def claim_task(
    key: str, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The human claim (docs/08 Card detail): `claim_task` at the human door.

    A human bearer (level None) takes the `lease.human_ttl_days` window and is
    not the `needs_human` guard's target — that guard fires for agents only,
    while the damaged-column consult runs before the kind is learned and refuses
    at either kind (docs/06 `claim_task`, KBN-58). The stage, blocker, level,
    domain and cap guards are the service's, exactly as the MCP tool meets
    them, in the one transaction this door opens; a lost race answers
    `ALREADY_CLAIMED` through the app's 403 renderer with the service's own
    body. The answer is the tool's own: `{key, attempt, stage,
    lease_expires_at}`.
    """

    async with transaction() as conn:
        card = await find_card(conn, key)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        card, attempt = await claim(conn, card_ref=key, actor_id=actor.id)
        return {
            "key": card.key,
            "attempt": attempt.id,
            "stage": card.stage,
            "lease_expires_at": attempt.lease_expires_at,
        }


@router.get("/projects/{ref}/agents/{actor_id}/stats")
async def agent_stats_route(
    ref: str,
    actor_id: str,
    request: Request,
    authorization: str = Header(default=""),
) -> dict[str, Any]:
    """Per-agent stats (docs/08 Agents: "Per-agent stats", KBN-86).

    Answered by `attempts.service.agent_stats` — the read-side extension
    through the service layer of the module that owns the `attempts` table.
    The actor is addressed by the id the registry row carries (the page reads
    stats by the id the registry answered); an id no actor answers is
    `UNKNOWN_ACTOR`. The bearer authenticates through the same `authenticate`
    scoped by the project (the KBN-83/85 pattern), and the route holds no rule
    of its own — a refusal rides the app's 403 renderer.
    """

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        return await agent_stats(conn, project_id=scope, actor_id=actor_id)


@router.get("/projects/{ref}/costs")
async def costs_dashboard_route(
    ref: str,
    request: Request,
    authorization: str = Header(default=""),
) -> dict[str, Any]:
    """The costs dashboard (docs/08 Costs, KBN-90): the single door of the
    dashboard's door family — one GET answering the page's cuts in one body.

    Answered by `attempts.service.cost_dashboard` — the read-side extension
    through the service layer of the module that owns the `attempts` table and
    the `usage` column it reads (the KBN-86 stats door's placement precedent).
    The bearer authenticates through the same `authenticate` scoped by the
    project (the KBN-83/85 pattern), and the route holds no rule of its own —
    a refusal rides the app's 403 renderer.
    """

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        return await cost_dashboard(conn, project_id=scope)
