"""Thin REST transport for the `gitops` module (docs/06, docs/09 boundary).

The ledger is read here; it is written by `link` and `report` on the CLI and
over MCP, and since KBN-83 a report rides the human door too — the
mark-merged form (docs/08 Card detail, 07-merging) is the human-side writer
for merges done by hand in plain git. `link_branch` keeps its current doors.
Nothing in this module runs git (docs/09-enforcement): the ledger holds branch state
as reported by whoever worked on the card. The page's door here (the
mark-merged form) authenticates through `actors.service.authenticate_ui` —
the session cookie first, the pasted bearer after (docs/08 Auth, KBN-96) —
scoped by the card's project, opens the same `transaction` the MCP handler
opens, calls the same service function with the resolved actor id, and lets a
refusal propagate to the app's 403 renderer unchanged (docs/06, Two doors one
service layer, M3 amendment). The ledger read is not a door of the page and
stays bearer-only.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict

from ...core.db import readonly, transaction
from ...core.session import SESSION_COOKIE
from ...core.tokens import bearer_presentation
from ..actors.service import authenticate, authenticate_ui
from ..cards.service import find_card
from .service import ledger
from .service import report as report_of

router = APIRouter(tags=["gitops"])


class BranchAsk(BaseModel):
    """The mark-merged form's body (docs/08): the branch and the head sha, and
    the state word the service's closed set decides. The outer kind only — the
    namespace, the linked-branch and frozen-row guards are
    `gitops.service.report`'s."""

    model_config = ConfigDict(extra="forbid")

    branch: str
    state: str
    head_sha: str | None = None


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


@router.post("/cards/{key}/branches")
async def report_branch_state(
    key: str, ask: BranchAsk, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The mark-merged form at the human door (docs/08, 07-merging):
    `report_branch_state`.

    Every guard is `gitops.service.report`'s — the branch namespace, the
    linked-branch `CONFLICT`, the state set, the dead-edge cleanup a `merged`
    report carries, and the frozen-row refusal on a `done` card's ledger
    (KBN-79, docs/02-rules) — in the one transaction this door opens, so
    nothing of a refused report lands and the old ledger row stays byte-identical.
    The answer is the tool's own: `{branch, status, head_sha}`.
    """

    async with transaction() as conn:
        card = await find_card(conn, key)
        actor = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=card.project_id,
        )
        row = await report_of(
            conn,
            card_ref=key,
            branch=ask.branch,
            state=ask.state,
            head_sha=ask.head_sha,
            actor_id=actor.id,
        )
        return {"branch": row.branch, "status": row.status, "head_sha": row.head_sha}
