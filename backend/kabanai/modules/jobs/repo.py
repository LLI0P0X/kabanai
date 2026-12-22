"""SQL for `translation_jobs` (docs/09: repo.py owns the SQL, no rules here).

One read and one write per lifecycle move: the queue pick, the idempotency
guard read, the insert, the lease, the close, the fail charge and the sweep's
re-queue. The two cross-module reads are legal while there is one database
(docs/09 split rules) and neither writes: the pick joins `cards` for the
project filter the claim is scoped by, and the language set joins
`humans`/`project_members` — the enqueue rule's derivation of the project's
languages from its humans' own `default_lang` (KBN-93's recorded reading).

The idempotency the DDL declares — `UNIQUE (card_id, lang, src_hash)` — is
read before the insert rather than caught after it: every enqueue runs inside
the card-edit transaction whose `BEGIN IMMEDIATE` already holds the store's
write lock (docs/09-enforcement), so the guard read and the insert cannot
interleave with another enqueue of the same card, and the constraint stays
the declarative backstop the docs name.
"""

from __future__ import annotations

from sqlalchemy import insert, select, update

from ...core.dtime import expired, now_text
from ...core.ulid import new_ulid
from ..actors.models import HUMANS, PROJECT_MEMBERS
from ..cards.models import CARDS
from .models import TRANSLATION_JOBS, JobRow


async def find_job(conn, *, job_id: str) -> JobRow | None:
    """The row a route's `{id}` names, or None — the caller answers `UNKNOWN_JOB`."""

    found = await conn.execute(select(TRANSLATION_JOBS).where(TRANSLATION_JOBS.c.id == job_id))
    hit = found.first()
    if hit is None:
        return None
    return JobRow(**hit._asdict())


async def find_by_triple(conn, *, card_id: str, lang: str, src_hash: str) -> JobRow | None:
    """The idempotency guard read: the row this `(card_id, lang, src_hash)`
    already carries, if any — the UNIQUE the DDL declares, read before the
    insert so a second enqueue of the same fact changes nothing."""

    found = await conn.execute(
        select(TRANSLATION_JOBS).where(
            TRANSLATION_JOBS.c.card_id == card_id,
            TRANSLATION_JOBS.c.lang == lang,
            TRANSLATION_JOBS.c.src_hash == src_hash,
        )
    )
    hit = found.first()
    if hit is None:
        return None
    return JobRow(**hit._asdict())


async def next_queued(conn, *, project_ids: list[str]) -> JobRow | None:
    """The first queued job of the named projects — FIFO by `created_at`, the
    id breaking a same-microsecond tie so the pick is deterministic. The
    project filter is the join: the queue table carries no project column, and
    a claim is scoped by the projects its bearer's token names (docs/03
    api_tokens, KBN-93's recorded reading)."""

    row = (
        await conn.execute(
            select(TRANSLATION_JOBS)
            .join(CARDS, TRANSLATION_JOBS.c.card_id == CARDS.c.id)
            .where(
                TRANSLATION_JOBS.c.status == "queued",
                CARDS.c.project_id.in_(project_ids),
            )
            .order_by(TRANSLATION_JOBS.c.created_at, TRANSLATION_JOBS.c.id)
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    return JobRow(**row._asdict())


async def for_card(conn, *, card_id: str) -> list[JobRow]:
    """The card's job rows, oldest first — the audit read an operator (and the
    tests that pin the queue) walk by."""

    rows = await conn.execute(
        select(TRANSLATION_JOBS)
        .where(TRANSLATION_JOBS.c.card_id == card_id)
        .order_by(TRANSLATION_JOBS.c.created_at, TRANSLATION_JOBS.c.id)
    )
    return [JobRow(**hit._asdict()) for hit in rows]


async def insert_job(conn, *, card_id: str, lang: str, src_hash: str) -> JobRow:
    """The enqueue write: one row, `queued`, no lease, no attempts (docs/03)."""

    stamp = now_text()
    row = JobRow(
        id=new_ulid(),
        card_id=card_id,
        lang=lang,
        src_hash=src_hash,
        status="queued",
        lease_expires_at=None,
        attempts=0,
        error=None,
        created_at=stamp,
        updated_at=stamp,
    )
    await conn.execute(
        insert(TRANSLATION_JOBS).values(
            id=row.id,
            card_id=row.card_id,
            lang=row.lang,
            src_hash=row.src_hash,
            status=row.status,
            lease_expires_at=row.lease_expires_at,
            attempts=row.attempts,
            error=row.error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
    )
    return row


async def lease_job(conn, *, job_id: str, lease_expires_at: str) -> None:
    """The claim's write: the row leaves the queue, the lease stamp is set."""

    await conn.execute(
        update(TRANSLATION_JOBS)
        .where(TRANSLATION_JOBS.c.id == job_id)
        .values(status="leased", lease_expires_at=lease_expires_at, updated_at=now_text())
    )


async def mark_done(conn, *, job_id: str) -> None:
    """The result's write: the row lands `done`, the lease is over."""

    await conn.execute(
        update(TRANSLATION_JOBS)
        .where(TRANSLATION_JOBS.c.id == job_id)
        .values(status="done", lease_expires_at=None, updated_at=now_text())
    )


async def write_fail(conn, *, job_id: str, status: str, attempts: int, error: str) -> None:
    """The fail's write: the charge, the error and the next status — `queued`
    for the retry, `failed` once `translation.max_attempts` is reached (docs/03).
    The lease is over either way."""

    await conn.execute(
        update(TRANSLATION_JOBS)
        .where(TRANSLATION_JOBS.c.id == job_id)
        .values(
            status=status,
            attempts=attempts,
            error=error,
            lease_expires_at=None,
            updated_at=now_text(),
        )
    )


async def requeue(conn, *, job_id: str) -> None:
    """The sweep's write: a dead lease returns the job to the pool, claimable
    again, the lease stamp cleared (docs/03-notes: the same machinery as card
    leases; KBN-93's recorded reading charges no attempt for it)."""

    await conn.execute(
        update(TRANSLATION_JOBS)
        .where(TRANSLATION_JOBS.c.id == job_id)
        .values(status="queued", lease_expires_at=None, updated_at=now_text())
    )


async def dead_leases(conn) -> list[JobRow]:
    """Leased rows whose lease has died — the housekeeping sweep's job leg,
    the same read shape `attempts.repo.dead_leases` keeps for the attempt leg."""

    rows = await conn.execute(select(TRANSLATION_JOBS).where(TRANSLATION_JOBS.c.status == "leased"))
    return [
        JobRow(**hit._asdict())
        for hit in rows
        if hit.lease_expires_at is not None and expired(hit.lease_expires_at)
    ]


async def job_langs(conn, *, project_id: str) -> list[str]:
    """The project's humans' distinct `default_lang`, ordered — the language set
    the enqueue rule derives (KBN-93's recorded reading: the owner's decision
    of 2026-12-22, any language each human carries; no setting names a list, so
    no key joins). A cross-module read: `humans` and `project_members` are the
    actors module's tables, read here and written nowhere."""

    rows = await conn.execute(
        select(HUMANS.c.default_lang)
        .select_from(HUMANS.join(PROJECT_MEMBERS, PROJECT_MEMBERS.c.actor_id == HUMANS.c.actor_id))
        .where(PROJECT_MEMBERS.c.project_id == project_id)
        .distinct()
        .order_by(HUMANS.c.default_lang)
    )
    return [row[0] for row in rows]
