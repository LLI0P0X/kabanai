"""Rules for attempts, leases, debrief routing and escalation (docs/02, docs/05,
docs/06).

One module owns every write to `attempts` and every lease decision: claim
(guard-query + insert in one transaction, per-card asyncio lock — docs/05
promises exactly one winner among racing claimants), heartbeat, close, debrief
routing (docs/02 table), hand release, housekeeping expiry, and the attempt
budget that raises `min_level`. Transports call these; they hold no rules.

Routing, budget counting and housekeeping are derived by query, never stored as
counters (docs/03-notes): nothing can drift away from the rows.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ...core.dtime import (
    MINUTES_PER_DAY,
    expired,
    now_text,
    older_than,
    plus_days,
    plus_minutes,
)
from ...core.errors import (
    ALREADY_CLAIMED,
    ILLEGAL_MOVE,
    LEVEL_REQUIRED,
    NO_TASK,
    NOT_LEASE_HOLDER,
    ROLE_REQUIRED,
    STALE_LEASE,
    UNKNOWN_ACTOR,
    UNKNOWN_ATTEMPT,
    reject,
)
from ...core.limits import require_count, require_tokens
from ...core.locks import guard
from ...events.bus import feed, publish
from ..actors.service import (
    actor as actor_of,
)
from ..actors.service import (
    domains_of,
    level_of,
    max_concurrent_of,
    role_of,
    set_status,
)
from ..cards.models import CardRow
from ..cards.repo import links_of
from ..cards.service import (
    blocking_open,
    create,
    find_card,
    flag,
    link,
    list_stage,
    move,
    pickable,
    raise_level,
    set_assignee,
)
from ..projects.service import find_project, resolve
from .events import MODULE
from .models import (
    COUNTED_OUTCOMES,
    COUNTED_STATUSES,
    FAILURE_CLASSES,
    OUTCOMES,
    AttemptRow,
)
from .repo import (
    close as close_attempt,
)
from .repo import (
    dead_leases,
    for_card,
    insert_attempt,
    live_count,
    live_for,
    live_lease,
    refresh_lease,
)
from .repo import (
    find as attempt_find,
)

# Card destination per failure_class, the docs/02 routing table restated as data.
ROUTING_STAGE: Mapping[str, str] = {
    "spec_unclear": "refinement",
    "too_hard": "ready",
    "test_fail": "ready",
    "env": "ready",
    "access": "ready",
    "timeout": "ready",
    "other": "ready",
}

# The label and the failure class the server itself routes with (docs/02 env row).
INFRA_FIX_LABEL = "infra-fix"
FAILURE_CLASS_TIMEOUT = "timeout"


async def find_attempt(conn, ref: str) -> AttemptRow:
    found = await attempt_find(conn, ref)
    if found is None:
        raise reject(UNKNOWN_ATTEMPT, f"no attempt {ref}")
    return found


async def lease_of(conn, *, project_id: str, actor_id: str) -> AttemptRow | None:
    """The live lease an actor holds; `whoami` reports it (docs/05)."""

    held = await live_for(conn, actor_id=actor_id)
    if not held:
        return None
    project = await find_project(conn, project_id)
    for row in held:
        card = await find_card(conn, row.card_id)
        if card.project_id == project.id:
            return row
    return None


async def _ttl(conn, *, project_id: str, actor_id: str) -> tuple[str, int]:
    """(expiry stamp, TTL in minutes): humans get `lease.human_ttl_days`, agents
    `lease.agent_ttl_min` (docs/05-leases; a human lease is simply longer and
    carries no heartbeat duty)."""

    settings = await resolve(conn, project_id)
    level = await level_of(conn, project_id=project_id, actor_id=actor_id)
    if level is None:
        stamp = plus_days(now_text(), settings.lease.human_ttl_days)
        return stamp, settings.lease.human_ttl_days * MINUTES_PER_DAY
    return plus_minutes(now_text(), settings.lease.agent_ttl_min), settings.lease.agent_ttl_min


async def claim(conn, *, card_ref: str, actor_id: str) -> tuple[CardRow, AttemptRow]:
    """Atomic claim (docs/05): the guard-query and the insert run in one
    transaction under a per-card lock, so two racing claimants always produce
    exactly one winner — the loser gets `ALREADY_CLAIMED {assignee, expires_at}`.

    Re-claiming while still holding the lease is idempotent (docs/06): the live
    lease is returned and no second attempt row is written.
    """

    entry = await find_card(conn, card_ref)
    async with guard("card", entry.id):
        card = await find_card(conn, entry.id)
        lease = await live_lease(conn, card_id=card.id)
        if lease is not None:
            if lease.actor_id == actor_id and card.stage == "in_progress":
                return card, lease
            raise reject(
                ALREADY_CLAIMED,
                f"card {card.key} is leased until {lease.lease_expires_at}",
                details={"assignee": lease.actor_id, "expires_at": lease.lease_expires_at},
            )
        if card.stage != "ready":
            raise reject(
                ILLEGAL_MOVE,
                f"only a `ready` card may be claimed; {card.key} is in {card.stage}",
            )
        blockers = await blocking_open(conn, card.id)
        if blockers:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} is blocked by {', '.join(blockers)}",
                details={"blocked_by": blockers},
            )
        level = await level_of(conn, project_id=card.project_id, actor_id=actor_id)
        if json.loads(card.flags).get("needs_human") is True and level is not None:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} waits for a human; an agent may not claim it",
                details={"flag": "needs_human"},
            )
        if level is not None and card.min_level > level:
            raise reject(
                LEVEL_REQUIRED,
                f"{card.key} needs level {card.min_level}; the actor is at {level}",
                details={"required": card.min_level, "actual": level},
            )
        allowed = await domains_of(conn, project_id=card.project_id, actor_id=actor_id)
        if allowed and card.domain not in allowed:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} is domain {card.domain}; the actor is restricted to {allowed}",
                legal=allowed,
            )
        capacity = await max_concurrent_of(conn, actor_id=actor_id)
        held = await live_count(conn, actor_id=actor_id)
        require_count("actor.live_leases", held, capacity)
        expires_at, _window = await _ttl(conn, project_id=card.project_id, actor_id=actor_id)
        attempt = await insert_attempt(
            conn,
            card_id=card.id,
            actor_id=actor_id,
            stage_from=card.stage,
            lease_expires_at=expires_at,
        )
        await set_assignee(conn, card_id=card.id, actor_id=actor_id)
        who = await actor_of(conn, actor_id)
        await move(
            conn,
            card_ref=card.id,
            actor_id=actor_id,
            to_stage="in_progress",
            reason=f"claimed by {who.name}",
        )
        await publish(
            conn,
            module=MODULE,
            type="attempt.started",
            project_id=card.project_id,
            card_id=card.id,
            attempt_id=attempt.id,
            actor_id=actor_id,
            payload={
                "stage_from": card.stage,
                "min_level": card.min_level,
                "lease_expires_at": attempt.lease_expires_at,
            },
        )
        if level is not None:
            await set_status(conn, project_id=card.project_id, actor_id=actor_id, status="working")
        return await find_card(conn, card.id), attempt


async def heartbeat(
    conn,
    *,
    project_ref: str,
    actor_id: str,
    attempt_ref: str | None = None,
) -> AttemptRow:
    """`heartbeat`, and the refresh every authenticated call performs
    (docs/05-leases): `lease_expires_at = now + TTL`, `heartbeat_at` recorded.

    There is no renewal cap, but an attempt older than `lease.stale_factor` x
    TTL gets the `needs_human` flag instead of another silent renewal, and a
    lease that already died is a `STALE_LEASE` refusal — the agent must stop
    and re-read the card.
    """

    project = await find_project(conn, project_ref)
    if attempt_ref is not None:
        attempt = await find_attempt(conn, attempt_ref)
    else:
        found = await lease_of(conn, project_id=project.id, actor_id=actor_id)
        if found is None:
            raise reject(NOT_LEASE_HOLDER, "the actor holds no live lease to refresh")
        attempt = found
    if attempt.status != "leased":
        raise reject(STALE_LEASE, f"attempt {attempt.id} is closed as {attempt.status}")
    if expired(attempt.lease_expires_at):
        raise reject(
            STALE_LEASE,
            f"the lease on attempt {attempt.id} died at {attempt.lease_expires_at}",
            details={"lease_expires_at": attempt.lease_expires_at},
        )
    expires_at, ttl_minutes = await _ttl(conn, project_id=project.id, actor_id=attempt.actor_id)
    await refresh_lease(
        conn,
        attempt_id=attempt.id,
        lease_expires_at=expires_at,
        heartbeat_at=now_text(),
    )
    card = await find_card(conn, attempt.card_id)
    await publish(
        conn,
        module=MODULE,
        type="lease.touched",
        project_id=project.id,
        card_id=card.id,
        attempt_id=attempt.id,
        actor_id=attempt.actor_id,
        payload={"lease_expires_at": expires_at},
    )
    settings = await resolve(conn, project.id)
    stale_window = ttl_minutes * settings.lease.stale_factor
    if older_than(attempt.started_at, stale_window):
        await flag(conn, card_ref=card.id, actor_id=attempt.actor_id, set={"needs_human": True})
    return await find_attempt(conn, attempt.id)


async def complete(
    conn,
    *,
    attempt_ref: str,
    outcome: str,
    verification_results: list[dict] | None = None,
    pointers: dict | None = None,
    usage: dict | None = None,
) -> AttemptRow:
    """`complete_attempt`: closes the row's life as `completed` and records the
    debrief verdict as `outcome` (docs/03-notes: `status` is about the row,
    `outcome` is the verdict). Idempotent per attempt_id.

    Success with declared verification commands is enforced where the card
    enters `review_queue` (docs/02, docs/06), not here, so an agent reporting
    failing results can still close honestly and route a debrief.
    """

    attempt = await find_attempt(conn, attempt_ref)
    if outcome not in OUTCOMES:
        raise reject(
            ILLEGAL_MOVE,
            f"outcome must be one of {sorted(OUTCOMES)}",
            legal=sorted(OUTCOMES),
        )
    if attempt.status != "leased":
        if attempt.status == "completed" and attempt.outcome == outcome:
            return attempt
        raise reject(
            ILLEGAL_MOVE,
            f"attempt {attempt.id} is already closed as {attempt.status} "
            f"(outcome {attempt.outcome})",
        )
    card = await find_card(conn, attempt.card_id)
    settings = await resolve(conn, card.project_id)
    fields: dict[str, Any] = {"outcome": outcome}
    if verification_results is not None:
        blob = json.dumps(verification_results, ensure_ascii=False)
        require_tokens("attempt.verification_results", blob, settings.limits.card_payload_tokens)
        fields["verification_results"] = blob
    if pointers is not None:
        fields["pointers"] = json.dumps(pointers, ensure_ascii=False)
    if usage is not None:
        fields["usage"] = json.dumps(usage, ensure_ascii=False)
    await close_attempt(conn, attempt_id=attempt.id, status="completed", fields=fields)
    await publish(
        conn,
        module=MODULE,
        type="attempt.completed",
        project_id=card.project_id,
        card_id=card.id,
        attempt_id=attempt.id,
        actor_id=attempt.actor_id,
        payload={"outcome": outcome, "card_stage": card.stage},
    )
    return await find_attempt(conn, attempt.id)


async def post_debrief(
    conn,
    *,
    attempt_ref: str,
    failure_class: str,
    summary: str,
    pointers: dict | None = None,
    suggestion: str | None = None,
) -> AttemptRow:
    """`post_debrief`: closes the attempt as a failure and applies the docs/02
    routing table in the same transaction — the card destination and the
    additional effect (infra-fix card, `blocked_by`, `needs_human`) — then the
    attempt budget, which raises `min_level` on exhaustion.

    The card move is attributed to whoever produced the attempt, because that
    actor owns the lease the routing releases; the posting actor may be another
    human re-debriefing an old row.
    """

    if failure_class not in FAILURE_CLASSES:
        raise reject(
            ILLEGAL_MOVE,
            f"failure_class must be one of {sorted(FAILURE_CLASSES)}",
            legal=sorted(FAILURE_CLASSES),
        )
    attempt = await find_attempt(conn, attempt_ref)
    if attempt.status != "leased":
        if attempt.failure_class == failure_class:
            return attempt
        raise reject(
            ILLEGAL_MOVE,
            f"attempt {attempt.id} is already closed as {attempt.status}",
        )
    mover = attempt.actor_id
    card = await find_card(conn, attempt.card_id)
    settings = await resolve(conn, card.project_id)
    require_tokens("attempt.summary", summary, settings.limits.debrief_summary_tokens)
    fields: dict[str, Any] = {
        "outcome": "failure",
        "failure_class": failure_class,
        "summary": summary,
    }
    if suggestion is not None:
        fields["suggestion"] = suggestion
    if pointers is not None:
        fields["pointers"] = json.dumps(pointers, ensure_ascii=False)
    await close_attempt(conn, attempt_id=attempt.id, status="failed", fields=fields)
    await publish(
        conn,
        module=MODULE,
        type="attempt.debriefed",
        project_id=card.project_id,
        card_id=card.id,
        attempt_id=attempt.id,
        actor_id=mover,
        payload={"failure_class": failure_class, "summary": summary},
    )
    destination = ROUTING_STAGE[failure_class]
    if card.stage != destination:
        await move(
            conn,
            card_ref=card.id,
            actor_id=mover,
            to_stage=destination,
            reason=f"debrief routed as {failure_class}",
        )
    if failure_class == "env":
        infra = await _open_infra_fix(conn, project_id=card.project_id)
        if infra is None:
            infra = await create(
                conn,
                project_ref=card.project_id,
                actor_id=mover,
                title=settings.guidance.infra_fix_title,
                description=summary,
                labels=[INFRA_FIX_LABEL],
                stage="ready",
                min_level=settings.escalation.infra_fix_min_level,
            )
        already = [row.to_card for row in await links_of(conn, card_id=card.id, type="blocked_by")]
        if infra.id not in already:
            await link(conn, from_ref=card.id, to_ref=infra.id, type="blocked_by", actor_id=mover)
    if failure_class == "access":
        await flag(conn, card_ref=card.id, actor_id=mover, set={"needs_human": True})
    level = await level_of(conn, project_id=card.project_id, actor_id=mover)
    if level is not None:
        failures = await failures_at_level(conn, card_id=card.id, level=level)
        if failures >= settings.escalation.attempt_budget_per_level:
            await raise_level(conn, card_ref=card.id, actor_id=mover, failures=failures)
    return await find_attempt(conn, attempt.id)


async def _open_infra_fix(conn, *, project_id: str) -> CardRow | None:
    """An open (not `done`) infra-fix card in this project, if one exists.

    docs/02 says one infra-fix card is enough: the routing reuses it instead of
    writing a pile of identical cards.
    """

    for row in await list_stage(conn, project_ref=project_id):
        if INFRA_FIX_LABEL in json.loads(row.labels) and row.stage != "done":
            return row
    return None


async def release(
    conn,
    *,
    attempt_ref: str,
    actor_id: str,
    reason: str,
) -> AttemptRow:
    """A human releases a live lease by hand: `abandoned`, audited, and still
    counted as a failure (docs/03-notes). The card returns to `ready` and the
    assignee mirror is cleared; agents have no such power.
    """

    attempt = await find_attempt(conn, attempt_ref)
    if attempt.status != "leased":
        raise reject(ILLEGAL_MOVE, f"attempt {attempt.id} is already closed as {attempt.status}")
    card = await find_card(conn, attempt.card_id)
    if await level_of(conn, project_id=card.project_id, actor_id=actor_id) is not None:
        raise reject(ROLE_REQUIRED, "only a human releases a lease by hand")
    role = await role_of(conn, project_id=card.project_id, actor_id=actor_id)
    if role is None:
        raise reject(UNKNOWN_ACTOR, f"{actor_id} is not a member of this project")
    await close_attempt(conn, attempt_id=attempt.id, status="abandoned")
    await publish(
        conn,
        module=MODULE,
        type="attempt.released",
        project_id=card.project_id,
        card_id=card.id,
        attempt_id=attempt.id,
        actor_id=actor_id,
        payload={"reason": reason},
    )
    if card.stage == "in_progress":
        await move(
            conn,
            card_ref=card.id,
            actor_id=attempt.actor_id,
            to_stage="ready",
            reason=f"lease released by hand: {reason}",
        )
    await set_assignee(conn, card_id=card.id, actor_id=None)
    producer_level = await level_of(conn, project_id=card.project_id, actor_id=attempt.actor_id)
    if producer_level is not None:
        await set_status(conn, project_id=card.project_id, actor_id=attempt.actor_id, status="idle")
    return await find_attempt(conn, attempt.id)


async def expire_leases(conn) -> list[AttemptRow]:
    """Housekeeping sweep (docs/03-notes, docs/05-leases): expired leases become
    `status=expired`, get the auto `timeout` debrief (text from
    `guidance.timeout_debrief`, so no service holds a literal), the card returns
    to `ready` with the assignee cleared, and the agent goes offline. Runs on the
    server tick (`housekeeping.tick_s`), which is the only closure backstop while
    the runner wrapper does not exist (docs/05-mvp).
    """

    processed: list[AttemptRow] = []
    for row in await dead_leases(conn):
        card = await find_card(conn, row.card_id)
        settings = await resolve(conn, card.project_id)
        await close_attempt(conn, attempt_id=row.id, status="expired")
        await publish(
            conn,
            module=MODULE,
            type="attempt.expired",
            project_id=card.project_id,
            card_id=row.card_id,
            attempt_id=row.id,
            actor_id=row.actor_id,
            payload={"lease_expires_at": row.lease_expires_at, "auto": True},
        )
        await publish(
            conn,
            module=MODULE,
            type="attempt.debriefed",
            project_id=card.project_id,
            card_id=row.card_id,
            attempt_id=row.id,
            actor_id=row.actor_id,
            payload={
                "failure_class": FAILURE_CLASS_TIMEOUT,
                "summary": settings.guidance.timeout_debrief,
                "auto": True,
            },
        )
        if card.stage == "in_progress":
            await move(
                conn,
                card_ref=card.id,
                actor_id=row.actor_id,
                to_stage="ready",
                reason="lease expired with no heartbeat",
            )
        await set_assignee(conn, card_id=card.id, actor_id=None)
        level = await level_of(conn, project_id=card.project_id, actor_id=row.actor_id)
        if level is not None:
            await set_status(
                conn,
                project_id=card.project_id,
                actor_id=row.actor_id,
                status="offline",
            )
            failures = await failures_at_level(conn, card_id=row.card_id, level=level)
            if failures >= settings.escalation.attempt_budget_per_level:
                await raise_level(
                    conn,
                    card_ref=card.id,
                    actor_id=row.actor_id,
                    failures=failures,
                )
        processed.append(row)
    return processed


async def failures_at_level(conn, *, card_id: str, level: int) -> int:
    """Failures counted against one level (docs/02-attempt-budget, docs/03-notes):
    `attempts` rows whose verdict is not success — counted from the row's life
    too when it died without one — plus `review.done` events with verdict
    `fail`, attributed to the level of whoever produced the reviewed attempt.
    The window starts at the last `card.escalated` row, because changing
    `min_level` resets the budget.
    """

    card = await find_card(conn, card_id)
    window = await feed(conn, card_id=card_id, type_in={"card.escalated"})
    since = window[-1].created_at if window else ""
    count = 0
    for row in await for_card(conn, card_id=card_id):
        if row.started_at <= since:
            continue
        if row.outcome == "success":
            continue
        if row.outcome is None and row.status not in COUNTED_STATUSES:
            continue
        if row.outcome is not None and row.outcome not in COUNTED_OUTCOMES:
            continue
        if await level_of(conn, project_id=card.project_id, actor_id=row.actor_id) != level:
            continue
        count += 1
    for event in await feed(conn, card_id=card_id, type_in={"review.done"}):
        if event.created_at <= since or event.payload.get("verdict") != "fail":
            continue
        reviewed = await attempt_find(conn, str(event.payload.get("attempt_id", "")))
        if reviewed is None:
            continue
        if await level_of(conn, project_id=card.project_id, actor_id=reviewed.actor_id) != level:
            continue
        count += 1
    return count


async def next_task(conn, *, project_ref: str, actor_id: str) -> tuple[CardRow, AttemptRow]:
    """`next_task` (docs/05-pickup): the server selects, then atomically claims —
    one call, one transaction, so the returned card is already leased.
    """

    project = await find_project(conn, project_ref)
    level = await level_of(conn, project_id=project.id, actor_id=actor_id)
    domains = await domains_of(conn, project_id=project.id, actor_id=actor_id)
    rows = await pickable(conn, project_id=project.id, level=level, domains=domains or None)
    if not rows:
        raise reject(
            NO_TASK,
            f"no card in project {project.name} is available to this actor",
            details={"project": project.name, "level": level},
        )
    return await claim(conn, card_ref=rows[0].id, actor_id=actor_id)


async def history(conn, *, card_ref: str, limit: int | None = None) -> list[AttemptRow]:
    """Debrief history for archaeology (docs/06 `get_attempts`), newest first."""

    card = await find_card(conn, card_ref)
    return await for_card(conn, card_id=card.id, limit=limit)


async def recent_debriefs(conn, *, card_ref: str, limit: int | None = None) -> list[AttemptRow]:
    """The debrief section of the agent payload (docs/04): default width is
    `limits.debriefs_in_payload`; a larger request is clamped, never padded.
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    wanted = limit if limit is not None else settings.limits.debriefs_in_payload
    if wanted <= 0:
        return []
    return await for_card(conn, card_id=card.id, limit=wanted)
