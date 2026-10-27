"""SQL for `card_branches` (docs/09: repo.py owns the SQL, no rules here).

State changes only because something was reported — there is no query here that
could ask a repository for truth (docs/07-git: the server never clones).
"""

from __future__ import annotations

from sqlalchemy import insert, select, update

from ...core.dtime import now_text
from .models import CARD_BRANCHES, BranchRow


async def find(conn, *, card_id: str, branch: str) -> BranchRow | None:
    hit = (
        await conn.execute(
            select(CARD_BRANCHES).where(
                CARD_BRANCHES.c.card_id == card_id, CARD_BRANCHES.c.branch == branch
            )
        )
    ).first()
    if hit is None:
        return None
    return BranchRow(**hit._asdict())


async def branch_rows(
    conn,
    *,
    card_id: str,
    branch: str | None = None,
    status: str | None = None,
) -> list[BranchRow]:
    """Ledger rows for a card; ordered by first report, oldest branch first."""

    stmt = select(CARD_BRANCHES).where(CARD_BRANCHES.c.card_id == card_id)
    if branch is not None:
        stmt = stmt.where(CARD_BRANCHES.c.branch == branch)
    if status is not None:
        stmt = stmt.where(CARD_BRANCHES.c.status == status)
    stmt = stmt.order_by(CARD_BRANCHES.c.branch)
    return [BranchRow(**hit._asdict()) for hit in await conn.execute(stmt)]


async def insert_branch(
    conn,
    *,
    card_id: str,
    branch: str,
    base: str,
    status: str,
) -> BranchRow:
    row = BranchRow(card_id=card_id, branch=branch, base=base, status=status)
    await conn.execute(
        insert(CARD_BRANCHES).values(
            card_id=row.card_id,
            branch=row.branch,
            base=row.base,
            status=row.status,
        )
    )
    return row


async def report(
    conn,
    *,
    card_id: str,
    branch: str,
    status: str,
    head_sha: str | None = None,
) -> None:
    """Move one ledger row's state; `reported_at` always moves with it."""

    fields: dict = {"status": status, "reported_at": now_text()}
    if head_sha is not None:
        fields["head_sha"] = head_sha
    await conn.execute(
        update(CARD_BRANCHES)
        .where(CARD_BRANCHES.c.card_id == card_id, CARD_BRANCHES.c.branch == branch)
        .values(**fields)
    )
