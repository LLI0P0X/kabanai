"""Rules for the branch <-> card ledger (docs/07-git, docs/09-external-work-services).

The server never clones, never runs git and never holds git-host credentials: a
branch becomes `pushed`, `merged` or `abandoned` here only because an actor
reported it so, and the branch name must live in the configured namespace.
Probing a repository for truth is a defect, not an oversight.

The module also owns the merge grant (docs/07-merging, docs/06 `request_merge`):
docs/09 names gitops as the module that "owns merge-order authority", and the
grant is that authority read — a validation that writes no row and publishes no
event, handing back the contract `{base, branch}` the executor performs the
sequence on. The merge itself runs elsewhere (the wrapper at M2, the agent's own
terminal at M1); the board hears of it only as the report this module ingests.
"""

from __future__ import annotations

from ...core.errors import (
    CONFLICT,
    ILLEGAL_MOVE,
    LEVEL_REQUIRED,
    ROLE_REQUIRED,
    reject,
)
from ...events.bus import feed, publish
from ..actors.service import role_of
from ..cards.columns import parse_column
from ..cards.service import (
    REVIEWER_ROLES,
    agent_level,
    blocking_open,
    drop_blocked_by_to,
    find_card,
    write_primary_branch,
)
from ..projects.service import resolve
from ..reviews.service import RISK_HUMAN, VERDICT_PASS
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
    if card.stage == "done":
        # docs/02-rules, settled over KBN-1: `done` is final, and a branch report
        # is not rewritten once the card it justified is closed. The ledger is a
        # record of statements as well as of git facts, so a report that lands on
        # a closed card would overwrite what its author believed when it spoke —
        # the audit trail this rule exists to keep. The correction is a **new card
        # with its own branch** carrying the true report; the old row stays.
        raise reject(
            ILLEGAL_MOVE,
            f"{card.key} is done: its ledger rows are frozen (02-rules — a branch "
            f"report is not rewritten once the card it justified is closed); the "
            f"correction is a new card with its own branch carrying the true report",
            details={"card": card.key, "branch": branch, "stage": card.stage},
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
    if state == "merged":
        # docs/07-merging: on the `merged` report, remove the `blocked_by` rows
        # that point at the merged card — dead edges, cleaned up in the report's
        # own transaction through the module that owns the table (KBN-79). No
        # successor waits on it: eligibility is derived from the target's stage.
        await drop_blocked_by_to(conn, card_id=card.id, actor_id=actor_id)
    updated = await find(conn, card_id=card.id, branch=branch)
    if updated is None:
        raise reject(CONFLICT, f"the ledger lost branch {branch} for {card.key}")
    return updated


async def grant(conn, *, card_ref: str, actor_id: str) -> dict[str, object]:
    """`request_merge`: the merge grant (docs/07-merging, docs/06).

    A read that writes nothing and publishes no event — the docs name no grant
    event, and a grant is a validation that hands back the contract
    `{base, branch}` the executor performs the sequence on (the wrapper at M2,
    the agent's own terminal at M1, 07-mvp). The rules are docs/07's, in its
    order, and each refusal names its code (KBN-79's recorded reading):

    - **review passed** — a `review.done` event with verdict `pass` exists for
      the card. The grant *reads* the review service's event (the way the budget
      query reads it) and re-judges nothing: the review rule is another card's.
      A card with no review, or with a failed one, is refused `ILLEGAL_MOVE` —
      the precondition pattern the `review_queue` and `done` gates answer with.
    - **merge-capable actor** — docs/07: an L2+ agent or a maintainer human;
      `risk=high` is human only. An agent below the level reads `LEVEL_REQUIRED`
      (the gate reads `stage.in_review`: docs/05's level table bundles "perform
      `in_review`, merge, `record_review"` at one level, and the review gate
      already reads that key for the bundle); `risk=high` asked of an agent and
      a human without the role answer `ROLE_REQUIRED` — 06-conventions names it
      "a human role the move needs".
    - **stacked-graph order** — a card an open `blocked_by` link still holds is
      refused `ILLEGAL_MOVE` naming every such target by key, the claim gate's
      shape. The check reads the board's own blocking answer (`blocking_open`:
      the target's stage is not `done`), because docs/02 settles that blocking
      is derived from the target's stage — a ledger-only reading ("the parent
      has a merged row") would misfire on the cards 02 exempts, a done spike
      parent never carrying one.

    The contract: `base` is the project's merge target (`git.default_branch` —
    09's table names it "merge target / base"; at grant time the stack has
    resolved, the parents merged and their branches deleted after the merge
    push, so the target is the default — the ledger row's recorded `base` is
    what the branch was cut from, not the contract's), and `branch` is the
    card's primary branch (`cards.branch`, the first link, what the `done` gate
    reads). A card carrying no branch answers `CONFLICT` naming that
    `link_branch` records one first — the `report_branch_state` row's shape for
    a branch the card never linked.
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    passed = any(
        event.payload.get("verdict") == VERDICT_PASS
        for event in await feed(conn, card_id=card.id, type_in={"review.done"})
    )
    if not passed:
        raise reject(
            ILLEGAL_MOVE,
            f"{card.key} has not passed review: the grant waits for the "
            f"review.done pass the review service owns (02-reviews)",
            details={"card": card.key, "stage": card.stage},
        )
    level = await agent_level(conn, project_id=card.project_id, actor_id=actor_id)
    if level is not None:
        if level < settings.stage.in_review:
            raise reject(
                LEVEL_REQUIRED,
                f"merging {card.key} needs level {settings.stage.in_review}; "
                f"the actor is at {level}",
                details={"required": settings.stage.in_review, "actual": level},
            )
        flags = parse_column("flags", card.flags, card_key=card.key)
        if flags.get("risk") == RISK_HUMAN:
            raise reject(
                ROLE_REQUIRED,
                f"{card.key} is risk={RISK_HUMAN}; 07-merging requires a human "
                f"merge for it",
                details={"risk": RISK_HUMAN},
            )
    else:
        role = await role_of(conn, project_id=card.project_id, actor_id=actor_id)
        if role not in REVIEWER_ROLES:
            raise reject(
                ROLE_REQUIRED,
                f"merging {card.key} needs a maintainer or owner of the project",
                legal=sorted(REVIEWER_ROLES),
                details={"role": role},
            )
    blockers = await blocking_open(conn, card.id)
    if blockers:
        names = [(await find_card(conn, target)).key for target in blockers]
        raise reject(
            ILLEGAL_MOVE,
            f"{card.key} is stacked on {', '.join(names)}, which are not merged: "
            f"the grant waits for the stacked-graph order (07-merging)",
            details={"blocked_by": names},
        )
    if card.branch is None:
        raise reject(
            CONFLICT,
            f"{card.key} carries no branch to merge; link_branch records one first",
        )
    return {"base": settings.git.default_branch, "branch": card.branch}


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
