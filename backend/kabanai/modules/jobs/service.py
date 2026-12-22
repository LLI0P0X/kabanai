"""Rules for the translation queue (docs/03-notes, docs/04-i18n, docs/06-jobs,
docs/09-external-work).

The board-side half of the translation service: the enqueue rule, the claim
lease, the result store and the fail retry. The server never translates (docs/09
hard rule) — the consumer is the external process that claims these jobs
(KBN-94); this module is the queue's owner, the claim the `job.*` event family's
registered owner ("jobs") always waited for.

The readings this module records (KBN-93, the card's filing pictures):

* **"Refinement" reads as the stage** (docs/04: "enqueued only at refinement or
  explicit refresh"): a canonical edit enqueues only when it lands while the
  card's stage is `refinement`, the hash actually changed, and
  `translation.mode != off`. An edit at any other stage keeps drift visible
  instead of enqueueing; a create is not a change (there is no prior text to
  drift from) and the split path retires the parent — neither enqueues. The
  explicit-refresh door is deferred: the acceptance names the change leg, and
  docs/06's contract names no refresh route. The mode gates the **enqueue**,
  not the claim: a job enqueued while the mode was on stays claimable after the
  flip to `off`, because `claim` re-reads no mode (docs/03:221 — the queue's
  claim side is the same machinery as card attempts, which reads no mode).
* **The language set is the project's humans' distinct `default_lang`** (owner
  decision 2026-12-22: the human side may use any language, not necessarily
  Russian — the Russian in docs/10's done-when is an example, not a boundary).
  No docs/09 setting names a language list, so the derivation reads existing
  rows and no new key joins; the canonical `en` is not excluded — the docs name
  no exclusion, and an `en` entry is display data like any other.
* **The job lease reads `lease.agent_ttl_min`** (docs/03: "the same machinery
  and TTL semantics as card attempts"): the consumer is a machine worker
  "shaped exactly like the agent runners" (docs/09), and `human_ttl_days` is
  the human-holding-a-card-by-hand TTL. No new setting joins.
* **A claim scans the bearer's `project:` scopes** — tokens are minted inside a
  project context (docs/03 api_tokens), so the issuing project is the queue the
  bearer reads, and a bearer naming none is refused rather than guessed at. The
  route family's scope kind is `jobs:translate`, the one the CLI's own minting
  example names.
* **The result write goes through the cards service**
  (`cards.service.store_translation`): `cards.i18n` is the cards module's
  column, and the one write path (docs/09) is why the jobs module asks for that
  write instead of making it — the `write_primary_branch` precedent, read
  across. The result is validated against the card's own caps
  (`limits.title_chars`, `limits.description_words`) and stored under the job's
  own `src_hash`.
* **A fail bumps `attempts` and re-queues until `translation.max_attempts`,
  then lands `failed` with the error** (docs/03-notes). The dead-lease sweep
  returns the job to `queued` **without** bumping `attempts`: the acceptance
  ties the charge to the fail post, and a dead worker is an infrastructure
  fact, not a verdict on the translation.
* **The queue table carries no holder column** (docs/03's DDL, shaped like
  `attempts` minus the actor): `result` and `fail` ask the row's status and
  never read the lease stamp — the late-close semantics of 06-conventions
  applied to the queue — and no holder check is possible or claimed.
"""

from __future__ import annotations

import json
from typing import Any

from ...core.dtime import now_text, plus_minutes
from ...core.errors import CONFLICT, NO_JOB, SCOPE_DENIED, UNKNOWN_JOB, UNKNOWN_TOKEN, reject
from ...core.locks import guard
from ...core.tokens import jobs_scope, project_scopes_of
from ...events.bus import publish
from ..actors.models import ActorRow
from ..actors.repo import find_token
from ..actors.service import authenticate
from ..cards.models import CardRow
from ..cards.service import find_card, store_translation
from ..projects.service import resolve
from .events import MODULE
from .models import JobRow
from .repo import (
    dead_leases,
    find_by_triple,
    find_job,
    insert_job,
    job_langs,
    lease_job,
    mark_done,
    next_queued,
    requeue,
    write_fail,
)

#: The scope kind the `/jobs/translations/*` family answers (docs/03 api_tokens,
#: docs/06-jobs): the one the CLI's own minting example names (`jobs:translate`).
TRANSLATE_KIND = "translate"

#: The stage the enqueue rule reads (docs/04-i18n): "enqueued only at refinement".
ENQUEUE_STAGE = "refinement"


async def authorize(conn, *, presentation: str) -> tuple[ActorRow, list[str]]:
    """The jobs-route bearer gate (docs/06-jobs): a valid token, the family's
    scope, and at least one project to scan.

    `authenticate` runs first — the token's own validity (unknown, revoked,
    expired, no actor) is the actors module's answer, rendered unchanged. What
    follows is the jobs rule: the route family's `jobs:<kind>` scope must be
    carried, and the bearer's `project:` scopes name the queue(s) the claim
    reads — a token minted with no project scope names no queue, and guessing
    one is how a worker would read a board it was never issued for.
    """

    actor = await authenticate(conn, presentation=presentation)
    token = await find_token(conn, presentation)
    if token is None:  # unreachable behind `authenticate`; the type demands the check
        raise reject(UNKNOWN_TOKEN, "no such token")
    scopes = json.loads(token.project_scopes)
    kind_scope = jobs_scope(TRANSLATE_KIND)
    if kind_scope not in scopes:
        raise reject(
            SCOPE_DENIED,
            f"the /jobs/translations routes need the {kind_scope} scope",
            legal=[kind_scope],
        )
    project_ids = project_scopes_of(scopes)
    if not project_ids:
        raise reject(
            SCOPE_DENIED,
            "the bearer names no project to scan; a jobs route reads the project "
            "its token was minted in",
        )
    return actor, project_ids


async def maybe_enqueue(conn, *, card: CardRow, canonical_hash: str, actor_id: str) -> None:
    """The enqueue rule (docs/04-i18n, docs/03-notes): the card's canonical text
    changed — decide whether that enqueues, and for which languages.

    The rule lives whole here; the cards module reports the fact and decides
    nothing: `translation.mode != off`, the card at `refinement`, and the
    project's humans' languages. Each language is one row keyed by
    `(card_id, lang, src_hash)` — the idempotency the DDL declares — so a
    second enqueue of the same triple is skipped by the guard read and emits no
    event: the feed's copy belongs to the row that landed, not to the ask that
    found it already there.
    """

    settings = await resolve(conn, card.project_id)
    if settings.translation.mode == "off":
        return
    if card.stage != ENQUEUE_STAGE:
        return
    for lang in await job_langs(conn, project_id=card.project_id):
        existing = await find_by_triple(
            conn, card_id=card.id, lang=lang, src_hash=canonical_hash
        )
        if existing is not None:
            continue
        await insert_job(conn, card_id=card.id, lang=lang, src_hash=canonical_hash)
        await publish(
            conn,
            module=MODULE,
            type="job.queued",
            project_id=card.project_id,
            card_id=card.id,
            actor_id=actor_id,
            payload={"lang": lang, "src_hash": canonical_hash},
        )


async def claim(conn, *, project_ids: list[str], actor_id: str) -> dict[str, Any]:
    """Atomic claim (docs/06-jobs): the same machinery as `claim_task` — the
    pick reads the queue inside the caller's write-locked transaction, the
    asyncio guard serialises in-process claimants, and the re-read inside it
    re-checks the candidate before the lease lands.

    The empty queue answers `NO_JOB` (docs/06's sibling of `NO_TASK`), and the
    source is the card's **current** canonical text: a job enqueued before an
    edit claims the text as it stands, and the result lands under the job's
    `src_hash` — the projection's staleness is what keeps that drift visible
    (docs/04-i18n). The answer also carries the project's resolved
    translation settings (`mode`, `model`, `endpoint`) — the delivery
    09-external-work's "per project settings" named, read from the same
    `resolve` the lease stamp reads (KBN-94's recorded reading).
    """

    job = await next_queued(conn, project_ids=project_ids)
    if job is None:
        raise reject(
            NO_JOB,
            f"no queued translation job in project(s) {sorted(project_ids)}",
            details={"projects": sorted(project_ids)},
        )
    async with guard("job", job.id):
        fresh = await find_job(conn, job_id=job.id)
        if fresh is None or fresh.status != "queued":
            raise reject(
                NO_JOB,
                f"job {job.id} left the queue between the pick and the lease",
                details={"job": job.id},
            )
        card = await find_card(conn, job.card_id)
        settings = await resolve(conn, card.project_id)
        expires_at = plus_minutes(now_text(), settings.lease.agent_ttl_min)
        await lease_job(conn, job_id=job.id, lease_expires_at=expires_at)
        await publish(
            conn,
            module=MODULE,
            type="job.claimed",
            project_id=card.project_id,
            card_id=card.id,
            actor_id=actor_id,
            payload={"lang": job.lang, "src_hash": job.src_hash},
        )
        return {
            "job": {
                "id": job.id,
                "card_id": job.card_id,
                "lang": job.lang,
                "src_hash": job.src_hash,
                "source": {"title": card.title_en, "description": card.description_en},
            },
            # The delivery 09-external-work named but 06-jobs never shaped: the
            # loop translates "per project settings" (docs/09), and the
            # consumer never opens the board DB — so the claim answer carries
            # the project's resolved translation settings, and the board's
            # deep-merge chain stays the single source of truth (KBN-94's
            # recorded reading; no host-side mirror can drift).
            "settings": {
                "mode": settings.translation.mode,
                "model": settings.translation.model,
                "endpoint": settings.translation.endpoint,
            },
        }


def _answer(job: JobRow, *, status: str, attempts: int, error: str | None) -> dict[str, Any]:
    """The result/fail answer: the job's landed state. docs/06 names no body
    for these two routes; the row's life is what the consumer acts on."""

    return {
        "job": {
            "id": job.id,
            "card_id": job.card_id,
            "lang": job.lang,
            "src_hash": job.src_hash,
            "status": status,
            "attempts": attempts,
            "error": error,
        }
    }


async def post_result(
    conn,
    *,
    job_id: str,
    actor: ActorRow,
    project_ids: list[str],
    title: str,
    description: str,
) -> dict[str, Any]:
    """The result leg (docs/06-jobs): validate, store under the job's
    `src_hash`, land the row `done` — one transaction, one feed copy.

    The job must be leased (the consumer claimed it): the row's status is
    asked and the lease stamp never read — the late-close semantics of
    06-conventions applied to the queue, "the same machinery and TTL
    semantics as card attempts" (docs/03-notes). The store is the cards
    module's write (`cards.service.store_translation`, the one write path):
    the caps are the card's own, and a refused cap rolls the whole transaction
    back — the job stays leased and nothing lands half-way.
    """

    job = await find_job(conn, job_id=job_id)
    if job is None:
        raise reject(UNKNOWN_JOB, f"no translation job {job_id}", details={"job": job_id})
    card = await find_card(conn, job.card_id)
    if card.project_id not in project_ids:
        raise reject(
            SCOPE_DENIED,
            f"job {job_id} belongs to a project the bearer does not reach",
            details={"job": job_id},
        )
    if job.status != "leased":
        raise reject(
            CONFLICT,
            f"job {job_id} is {job.status}; a result lands on a leased job only",
            details={"status": job.status},
        )
    await store_translation(
        conn,
        card_ref=card.id,
        lang=job.lang,
        title=title,
        description=description,
        src_hash=job.src_hash,
    )
    await mark_done(conn, job_id=job.id)
    await publish(
        conn,
        module=MODULE,
        type="job.done",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor.id,
        payload={"lang": job.lang, "src_hash": job.src_hash},
    )
    return _answer(job, status="done", attempts=job.attempts, error=job.error)


async def post_fail(
    conn,
    *,
    job_id: str,
    actor: ActorRow,
    project_ids: list[str],
    error: str,
) -> dict[str, Any]:
    """The fail leg (docs/06-jobs, docs/03-notes): the attempt is charged, the
    job re-queues until `translation.max_attempts`, then lands `failed` with
    the error. No silent retry: every post is charged and audited
    (`job.failed` carries the count), and a job past the cap or never claimed
    is refused (`CONFLICT`) like any job that is not leased."""

    job = await find_job(conn, job_id=job_id)
    if job is None:
        raise reject(UNKNOWN_JOB, f"no translation job {job_id}", details={"job": job_id})
    card = await find_card(conn, job.card_id)
    if card.project_id not in project_ids:
        raise reject(
            SCOPE_DENIED,
            f"job {job_id} belongs to a project the bearer does not reach",
            details={"job": job_id},
        )
    if job.status != "leased":
        raise reject(
            CONFLICT,
            f"job {job_id} is {job.status}; a fail lands on a leased job only",
            details={"status": job.status},
        )
    attempts = job.attempts + 1
    settings = await resolve(conn, card.project_id)
    status = "failed" if attempts >= settings.translation.max_attempts else "queued"
    await write_fail(conn, job_id=job.id, status=status, attempts=attempts, error=error)
    await publish(
        conn,
        module=MODULE,
        type="job.failed",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor.id,
        payload={"lang": job.lang, "error": error, "attempts": attempts},
    )
    return _answer(job, status=status, attempts=attempts, error=error)


async def expire_jobs(conn) -> list[JobRow]:
    """The housekeeping sweep's job leg (docs/09-external-work): a dead lease
    returns the job to the pool. The attempts machinery, walked: the sweep
    reads the leased rows whose stamp has died, re-queues them and audits the
    return (`job.queued` — the family has no expired member, and the queue's
    fact is that the work item is available again).

    `attempts` is **not** bumped: the acceptance ties the charge to the fail
    post, and a dead worker is an infrastructure fact, not a verdict on the
    translation — the recorded narrower reading (KBN-93).
    """

    processed: list[JobRow] = []
    for row in await dead_leases(conn):
        await requeue(conn, job_id=row.id)
        card = await find_card(conn, row.card_id)
        await publish(
            conn,
            module=MODULE,
            type="job.queued",
            project_id=card.project_id,
            card_id=row.card_id,
            payload={"lang": row.lang, "src_hash": row.src_hash},
        )
        processed.append(row)
    return processed
