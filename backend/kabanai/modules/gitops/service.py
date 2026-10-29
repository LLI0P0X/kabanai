"""Rules for the branch <-> card ledger (docs/07-git, docs/09-external-work-services).

The server never clones, never runs git and never holds git-host credentials: a
branch becomes `pushed`, `merged` or `abandoned` here only because an actor
reported it so, and the branch name must live in the configured namespace.
Probing a repository for truth is a defect, not an oversight.
"""

from __future__ import annotations

from ...core.errors import CONFLICT, ILLEGAL_MOVE, reject
from ...events.bus import publish
from ..cards.service import find_card, write_primary_branch
from ..projects.service import resolve
from .events import MODULE
from .models import BRANCH_STATUSES, BranchRow
from .repo import branch_rows, find, insert_branch
from .repo import report as report_branch


def _namespace(settings, key: str) -> str:
    """The only branches a card may own: `kaban/<KEY>` or `kaban/<KEY>-<slug>`."""

    return f"{settings.git.branch_prefix}/{key}"


async def link(
    conn,
    *,
    card_ref: str,
    branch: str,
    base: str | None = None,
    actor_id: str,
) -> BranchRow:
    """Record that a card is worked on in a branch (docs/07 naming).

    Stacked branches say so through `base`; the first link for a card becomes
    its primary branch (`cards.branch`), which is what `done` later checks. The pointer
    is the cards module's column, so the write is `write_primary_branch`'s — this module
    only owns the ledger rows and their audit (docs/09's one write path).
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    owned = _namespace(settings, card.key)
    if not branch.startswith(owned) or (len(branch) > len(owned) and branch[len(owned)] != "-"):
        raise reject(
            ILLEGAL_MOVE,
            f"branch {branch} is outside the namespace of {card.key}; "
            f"it must be {owned} or {owned}-<slug>",
            legal=[owned, f"{owned}-<slug>"],
        )
    chosen_base = base if base is not None else settings.git.default_branch
    if chosen_base == branch:
        raise reject(CONFLICT, "a branch cannot be its own base")
    if await find(conn, card_id=card.id, branch=branch) is not None:
        raise reject(CONFLICT, f"branch {branch} is already linked to {card.key}")
    row = await insert_branch(conn, card_id=card.id, branch=branch, base=chosen_base, status="open")
    await write_primary_branch(conn, card_ref=card_ref, branch=branch)
    await publish(
        conn,
        module=MODULE,
        type="branch.linked",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"branch": branch, "base": chosen_base},
    )
    return row


async def report(
    conn,
    *,
    card_ref: str,
    branch: str,
    state: str,
    head_sha: str | None = None,
    actor_id: str,
) -> BranchRow:
    """Apply a reported branch state to the ledger (never probed, docs/07)."""

    card = await find_card(conn, card_ref)
    if state not in BRANCH_STATUSES:
        raise reject(ILLEGAL_MOVE, f"branch state must be one of {sorted(BRANCH_STATUSES)}")
    settings = await resolve(conn, card.project_id)
    owned = _namespace(settings, card.key)
    if not branch.startswith(owned) or (len(branch) > len(owned) and branch[len(owned)] != "-"):
        raise reject(
            ILLEGAL_MOVE,
            f"branch {branch} is outside the namespace of {card.key}",
            legal=[owned, f"{owned}-<slug>"],
        )
    if await find(conn, card_id=card.id, branch=branch) is None:
        raise reject(
            CONFLICT,
            f"branch {branch} is not linked to {card.key}; link_branch records it first",
        )
    await report_branch(conn, card_id=card.id, branch=branch, status=state, head_sha=head_sha)
    await publish(
        conn,
        module=MODULE,
        type="branch.reported",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"branch": branch, "state": state, "head_sha": head_sha},
    )
    updated = await find(conn, card_id=card.id, branch=branch)
    if updated is None:
        raise reject(CONFLICT, f"the ledger lost branch {branch} for {card.key}")
    return updated


async def ledger(conn, *, card_ref: str) -> list[BranchRow]:
    """Every branch the ledger holds for a card, primary first by name order."""

    card = await find_card(conn, card_ref)
    return await branch_rows(conn, card_id=card.id)


async def merged_for(conn, *, card_ref: str) -> list[BranchRow]:
    card = await find_card(conn, card_ref)
    return await branch_rows(conn, card_id=card.id, status="merged")


async def primary(conn, *, card_ref: str) -> str | None:
    card = await find_card(conn, card_ref)
    return card.branch
