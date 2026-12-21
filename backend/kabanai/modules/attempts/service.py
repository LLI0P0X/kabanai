"""Rules for attempts, leases, debrief routing and escalation (docs/02, docs/05,
docs/06).

One module owns every write to `attempts` and every lease decision: claim
(guard-query + insert in one transaction whose write lock SQLite took at open —
docs/05 promises exactly one winner among racing claimants, and docs/09-enforcement
names `BEGIN IMMEDIATE` as the mechanism, because the cross-process half of that
promise is the lock's, not the asyncio mutex's), heartbeat, close, debrief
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
    INCOMPLETE_VERIFICATION,
    LEVEL_REQUIRED,
    MALFORMED_ARGUMENT,
    NO_TASK,
    NOT_LEASE_HOLDER,
    ROLE_REQUIRED,
    STALE_LEASE,
    UNKNOWN_ACTOR,
    UNKNOWN_ATTEMPT,
    reject,
)
from ...core.limits import has_room, require_room, require_tokens
from ...core.locks import guard
from ...events.bus import feed, publish
from ..actors.repo import find_agent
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
from ..cards.columns import ScanColumns, kind_word, parse_attempt_column, parse_column
from ..cards.models import CardRow
from ..cards.repo import links_of
from ..cards.service import (
    blocker_keys,
    create,
    declared_commands,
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
    for_actor_in_project,
    for_card,
    for_project,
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

#: The cap `claim_task` refuses against and `next_task` filters against: one
#: subject name, so both callers read one rule (docs/05-pickup, docs/09-config).
ACTOR_LEASES_SUBJECT = "actor.live_leases"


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


async def _live_leases(conn, *, actor_id: str) -> tuple[int, int | None]:
    """(live leases the actor holds, that actor's effective cap; `None` is no cap).

    docs/05-pickup puts the cap in the filter list ("fewer live leases than its
    effective `max_concurrent_attempts`"); the two callers cut that same fact
    differently — `claim_task` named a card and gets `BUDGET`, `next_task` names
    none and answers `NO_TASK`. The pair lives here so they cannot drift.

    The cap is `None` for an actor that is not an agent: `worker.max_concurrent_attempts`
    is the number a **runner** obeys (docs/09-config), and one session per attempt is
    the rule it encodes, so it has nothing to say about a human holding several cards.
    Both callers treat `None` as "no question to ask", and neither may turn it into a
    number: an invented cap would refuse a human for a limit no doc names.
    """

    return await live_count(conn, actor_id=actor_id), await max_concurrent_of(
        conn, actor_id=actor_id
    )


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
    transaction whose write lock SQLite took at open, so two racing claimants
    always produce exactly one winner — the loser gets `ALREADY_CLAIMED {assignee,
    expires_at}`, where `assignee` is the holder's **name** (docs/06: an id in that
    body would be a fact the caller cannot act on).

    The lock that carries the cross-process half of that promise is SQLite's:
    `core.db.transaction()` opens with `BEGIN IMMEDIATE`, so the live-lease guard
    below is read with the write lock already held and a second claimant blocks in
    front of its `BEGIN` rather than reading "no lease" (proven across processes by
    `tests/test_claim_race.py`). The asyncio `guard("card", …)` only serialises
    claimants inside one process; it cannot be the whole rule, and no index can
    stand in for either — a dead lease still carries `status='leased'` until
    housekeeping flips it.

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
            holder = await actor_of(conn, lease.actor_id)
            raise reject(
                ALREADY_CLAIMED,
                f"card {card.key} is leased to {holder.name} until {lease.lease_expires_at}",
                details={"assignee": holder.name, "expires_at": lease.lease_expires_at},
            )
        if card.stage != "ready":
            raise reject(
                ILLEGAL_MOVE,
                f"only a `ready` card may be claimed; {card.key} is in {card.stage}",
            )
        # `card_links` stores ids (docs/03) while a caller of the door speaks keys, so
        # this refusal answers in the vocabulary it was asked in — the `unlink_card`
        # precedent (cards/repo), and docs/06's rule that an id in a refusal body is a
        # fact the caller cannot act on: the next move is to finish *that* card by key.
        blockers = await blocker_keys(conn, card_id=card.id)
        if blockers:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} is blocked by {', '.join(blockers)}",
                details={"blocked_by": blockers},
            )
        level = await level_of(conn, project_id=card.project_id, actor_id=actor_id)
        # docs/06 06-conventions (KBN-58): this is a single-card consult, so damaged
        # `flags` text answers `MALFORMED_COLUMN` naming the card and the column, to
        # whoever named it — the parse runs before the `level is not None` check
        # below reads the caller's kind, so a human (level `None`) is refused the
        # same body an agent is. Nothing of the claim has been written yet, so the
        # refusal writes nothing.
        if (
            parse_column("flags", card.flags, card_key=card.key).get("needs_human") is True
            and level is not None
        ):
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
        held_leases, lease_cap = await _live_leases(conn, actor_id=actor_id)
        if lease_cap is not None:
            require_room(ACTOR_LEASES_SUBJECT, held_leases, lease_cap)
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
    """`heartbeat`: `lease_expires_at = now + TTL`, `heartbeat_at` recorded.

    docs/06 amendment (M1): this is the *only* refresh. docs/05's "any MCP call by
    the attempt refreshes automatically" is the runner wrapper's duty, and the wrapper
    does not exist in the runner-less MVP — an agent renews by calling this tool
    explicitly, and the backstop stays lease expiry (docs/05: housekeeping expires a
    dead lease, applies `timeout` routing, card returns to `ready`).

    Only the actor that produced the attempt refreshes it: naming another actor's
    `attempt_id` would keep that lease alive on someone else's behalf
    (`NOT_LEASE_HOLDER`). There is no renewal cap, but an attempt older than
    `lease.stale_factor` x TTL gets the `needs_human` flag instead of another silent
    renewal, and a lease that already died is a `STALE_LEASE` refusal — the agent must
    stop and re-read the card.
    """

    project = await find_project(conn, project_ref)
    if attempt_ref is not None:
        attempt = await find_attempt(conn, attempt_ref)
        if attempt.actor_id != actor_id:
            raise reject(
                NOT_LEASE_HOLDER,
                f"attempt {attempt.id} was produced by another actor; only its owner refreshes it",
                details={"owner": attempt.actor_id, "caller": actor_id},
            )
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


def _broken_field(item: Any) -> str | None:
    """The part of a reported verification item that fails, or `None` when the item says
    everything docs/03 types `attempts.verification_results` to hold.

    Each of the three parts is asked for separately so the refusal can name one part and
    show the item as sent: `cmd` and `output_ref` must be non-empty strings and `ok` a
    real boolean. A string sitting in the `ok` slot fails, because the CLI turns its
    verdict words into a boolean before it ever calls this service, so a `"true"` that
    reaches here is a type no door of this board produces (docs/06-conventions). Nothing
    is split, trimmed or coerced on the way: `cmd|ok|output_ref` is the terminal's
    grammar, separators past the third field belong to the third field, and re-cutting
    what a door already cut correctly would make the answer depend on the door. An entry
    that is not an object at all fails on `cmd` — it cannot say which command it reports,
    which is the first thing the `review_queue` entry gate asks an item for.
    """

    parts: Mapping[str, Any] = item if isinstance(item, Mapping) else {}
    for field in ("cmd", "ok", "output_ref"):
        value = parts.get(field)
        if field == "ok":
            if not isinstance(value, bool):
                return "ok"
        elif not isinstance(value, str) or not value:
            return field
    return None


def _require_object(column: str, reported: Any) -> None:
    """The whole-value guard **both** write paths of a pointer column call (docs/06, KBN-63).

    docs/03 types `attempts.pointers` and `attempts.usage` as JSON objects, so an
    argument whose *outer kind* is not an object does not fit the grammar that argument
    is declared with, and no reading of it may be stored as if it did. `complete` has
    asked this since 2026-11-02 (KBN-63); `post_debrief` joined the same day (KBN-65),
    and it joined by **calling this function** rather than by keeping a copy of the
    sentence: one column with two kind tests is two rules that drift, and the same
    non-object filed at the close and at a debrief must answer one identical body —
    which is what the pins of KBN-65 hold.

    Only the outer kind is asked, and the limit is the whole shape of the guard: the
    inner keys docs/03 and docs/04 sketch for these columns are not a grammar this
    build enforces (KBN-64 asks that and leaves it open), so `{}` and `{"branch": "b"}`
    are both stored exactly as sent, and a `commits` holding a number is not this
    build's refusal. `None` is not a refusal either — it says the verb was never handed
    that argument, and the column keeps what it has, which docs/03 defaults to `{}`.

    The answer is `MALFORMED_ARGUMENT` with `details` naming the `column` and the
    `found` kind, in the words the read guard already uses (`kind_word`, one
    vocabulary for one fact). It reads the ask and no board state, so the same value
    answers the same body wherever it is met: neither door of this build can produce
    the ask (each transport types the argument first — the transport case), and this
    layer holds it anyway because `complete` and `post_debrief` are the paths anything
    below the doors reaches those columns by.
    """

    if reported is not None and not isinstance(reported, dict):
        raise reject(
            MALFORMED_ARGUMENT,
            f"the {column} an attempt reports is the JSON object docs/03 declares for "
            f"that column; this one is {kind_word(reported)}",
            details={"column": column, "found": kind_word(reported)},
        )


async def _settle_close(conn, *, card: CardRow, producer_id: str) -> None:
    """The two facts **every** close the holder files itself settles (docs/05 "The close
    ends the working state"), in one call rather than a sentence apiece. The hand
    `release` settles the same two facts through this same call (docs/05, beside its
    moment 2), so no path that ends an attempt holds a second copy of the guard.

    Written in the caller's transaction beside the row change and its publish, through the
    owning modules' writers and nothing else (one write path): `set_assignee` is the cards
    module's own writer for the mirror — the same sanctioned service-to-service call
    `release` and the sweep make — and `set_status` is the only thing in this build that
    writes `agents.status`, audited by its own `agent.status_changed` (owner: actors), so
    this module publishes no status event itself.

    The guard is claim's and release's: `level_of` answers `None` for a human, and
    `set_status` would answer `UNKNOWN_ACTOR` ("only agents carry a status"), so a human
    closing its own walk leaves the registry untouched.

    The liveness test is the board's one predicate — `live_for`, the same filter the
    pickup capacity gate and `whoami` read, never a re-typed `dead_leases` variant — and
    it asks for a live lease on a card **other than this one**: since KBN-66 a row can sit
    `leased` with a dead stamp, and holding an actor `working` on such a row would strand
    the registry on a lease the sweep is about to take away, so an actor whose only other
    lease is dead goes `idle` now and the sweep still owns its `offline` later.

    What the settle does **not** do: move the card's stage (the completion close moves
    none, and the debrief close's move is the routing's, 02-routing), and touch
    `last_seen_at` (the heartbeat owns that column).
    """

    await set_assignee(conn, card_id=card.id, actor_id=None)
    producer_level = await level_of(conn, project_id=card.project_id, actor_id=producer_id)
    if producer_level is not None:
        still_held = await live_for(conn, actor_id=producer_id)
        if not any(row.card_id != card.id for row in still_held):
            await set_status(
                conn,
                project_id=card.project_id,
                actor_id=producer_id,
                status="idle",
            )


async def complete(
    conn,
    *,
    attempt_ref: str,
    outcome: str,
    actor_id: str | None = None,
    verification_results: list[dict] | None = None,
    pointers: dict | None = None,
    usage: dict | None = None,
) -> AttemptRow:
    """`complete_attempt`: closes the row's life as `completed` and records the
    debrief verdict as `outcome` (docs/03-notes: `status` is about the row,
    `outcome` is the verdict). Idempotent per attempt_id.

    docs/06 amendment: a caller that can be named is checked against the row. An agent
    may only close the attempt it produced — closing another agent's attempt would
    publish an `attempt.completed` the producing session never made (`NOT_LEASE_HOLDER`).
    A human, or the CLI working by hand with no bearer to name (`actor_id=None`), is the
    documented exception: docs/02's reviewer rule mirrored for closing.

    An `outcome=success` report that leaves a command this card declares
    unmentioned is refused `INCOMPLETE_VERIFICATION` **before** the row closes
    (docs/06): the lease stays live, so the actor runs what it skipped and
    completes the same `attempt_id` — a completed attempt is an audit record,
    and no verb amends its report afterwards, which is why the refusal belongs
    at the close and not later. What is asked here is *presence*, not verdict:
    an entry honestly reported `ok: false` named a command and closes, because
    the demand that each declared command actually passed stays with the
    `review_queue` door (docs/02), the backstop for whatever a close let
    through. A `failure` or `partial` outcome is never asked at all, so an agent
    in trouble can still close honestly and route a debrief.

    The report's two pointer objects are guarded at this same layer since
    2026-11-02 (KBN-63), and both refusals land before the row closes: each of
    `pointers` and `usage` must be the JSON object docs/03 declares for its column
    (`MALFORMED_ARGUMENT`, the **outer kind only** — the inner keys are not a grammar
    this build enforces), and each is measured as its own subject of
    `limits.card_payload_tokens` (`BUDGET`, nothing truncated). Neither stores a part
    of what it refused, so the attempt stays leased and the same `attempt_id` closes
    with a report that fits. docs/06 `complete_attempt` states both rules, names the
    subject each refusal prints, and says where each transport's own typed argument
    answers before this code is reached.

    A close also settles the producer and the card it worked on, at the same moment the
    row closes (docs/05 "The close ends the working state"): the card stops naming its
    producer as assignee, and an agent producer goes `idle` unless it still holds a lease
    that is actually live on a card other than this one — a dead-but-unswept row does not
    keep it `working`, because that lease belongs to the sweep. The close moves no stage
    and touches no `last_seen_at`.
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
    if actor_id is not None and actor_id != attempt.actor_id:
        caller_level = await level_of(conn, project_id=card.project_id, actor_id=actor_id)
        if caller_level is not None:
            raise reject(
                NOT_LEASE_HOLDER,
                f"attempt {attempt.id} was produced by {attempt.actor_id}; "
                f"{actor_id} does not hold it",
                details={"owner": attempt.actor_id, "caller": actor_id},
            )
    if verification_results is not None:
        # docs/06-conventions, the service case named on 2026-11-01 (KBN-38): every item
        # of the report is read before anything is stored, so both doors refuse alike —
        # this body is the same text at either end of the wire. Placed after the
        # idempotent early return, so an already-closed attempt is never refused
        # retroactively, and before the coverage block below, so that block only ever
        # walks items that can say what they report. Asked for *every* outcome, because
        # docs/03 types the column whatever the verdict is: an item with no `ok` is not
        # evidence that a command failed either. Shape stops here; whether the report
        # covers the card's declared commands is the question below, and a command nobody
        # declared is a stored fact rather than a refusal. No `legal`: the closed set of
        # verdict words belongs to the terminal's grammar, and at this layer the caller's
        # fix is a boolean, not a word.
        for index, item in enumerate(verification_results):
            field = _broken_field(item)
            if field is not None:
                raise reject(
                    MALFORMED_ARGUMENT,
                    "a reported verification result is an item with a non-empty cmd, "
                    f"a boolean ok and a non-empty output_ref; item {index} fails on {field}",
                    details={"index": index, "item": item, "field": field},
                )
    for column, reported in (("pointers", pointers), ("usage", usage)):
        # docs/06-conventions, the service case named on 2026-11-02 (KBN-63): the guard
        # is `_require_object` above, and since KBN-65 it is the one both write paths of
        # these columns call — `post_debrief` asks the same thing of the same column, so
        # the same value at the close and at a debrief answers one body and neither verb
        # owns a private half of the rule. Placed beside the item-shape guard above for
        # the same reasons: it reads the ask and no board state, it runs before the row
        # closes and before any part of the report is stored, and one body answers at
        # either end of the wire.
        _require_object(column, reported)
    if outcome == "success":
        # docs/06 `INCOMPLETE_VERIFICATION`: a success report must name every
        # verification command this card declares. Placed after the idempotent
        # early return above, so a retry of an already-closed attempt is never
        # refused retroactively, and before `close_attempt` below, so the
        # refusal stores nothing and the attempt stays leased: the actor runs
        # the command it skipped and completes the same `attempt_id`. Presence,
        # not verdict — an entry reported `ok: false` did name its command, and
        # the all-ok demand belongs to the `review_queue` door (docs/02).
        declared = declared_commands(card)
        reported = {
            str(item.get("cmd")) for item in (verification_results or []) if item.get("cmd")
        }
        missing = [cmd for cmd in declared if cmd not in reported]
        if missing:
            raise reject(
                INCOMPLETE_VERIFICATION,
                f"{card.key} declares verification commands this report does not cover: "
                f"{missing}",
                details={"missing": missing, "declared": declared},
            )
    settings = await resolve(conn, card.project_id)
    fields: dict[str, Any] = {"outcome": outcome}
    if verification_results is not None:
        blob = json.dumps(verification_results, ensure_ascii=False)
        require_tokens("attempt.verification_results", blob, settings.limits.card_payload_tokens)
        fields["verification_results"] = blob
    if pointers is not None:
        # docs/09 `limits.card_payload_tokens` is one cap with several subjects, and since
        # 2026-11-02 (KBN-63) `attempt.pointers` and `attempt.usage` are two more of those
        # subjects rather than new settings: no new key, because a wide report is the same
        # fact whichever column carries it. Measured on the text the column would hold —
        # the same form, and the same measure, as the sibling subject above — and refused
        # with `BUDGET` naming subject, unit, cap and measured, before `close_attempt`, so
        # nothing of the refused report is stored and the attempt stays live: the actor
        # files a narrower report under the same `attempt_id`. Nothing is ever truncated.
        # The kind guard above already holds these two values, so `json.dumps` cannot be
        # handed something this function did not already accept.
        blob = json.dumps(pointers, ensure_ascii=False)
        require_tokens("attempt.pointers", blob, settings.limits.card_payload_tokens)
        fields["pointers"] = blob
    if usage is not None:
        blob = json.dumps(usage, ensure_ascii=False)
        require_tokens("attempt.usage", blob, settings.limits.card_payload_tokens)
        fields["usage"] = blob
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
    # The close's two settled facts (docs/05 "The close ends the working state"), in this
    # same transaction as the row change and the publish above. One function holds them and
    # the debrief close calls the same one, so a close cannot settle one fact and skip the
    # other; what the settle does not do is written in its docstring.
    await _settle_close(conn, card=card, producer_id=attempt.actor_id)
    return await find_attempt(conn, attempt.id)


async def post_debrief(
    conn,
    *,
    attempt_ref: str,
    actor_id: str | None = None,
    failure_class: str,
    summary: str,
    pointers: dict | None = None,
    suggestion: str | None = None,
) -> AttemptRow:
    """`post_debrief`: closes the attempt as a failure and applies the docs/02
    routing table in the same transaction — the card destination and the
    additional effect (infra-fix card, `blocked_by`, `needs_human`) — then the
    attempt budget, which raises `min_level` on exhaustion.

    The `pointers` this report writes into `attempts.pointers` is asked the two things
    the close already asks of that column — its **outer kind**, and its **width**
    against the existing cap subject `attempt.pointers` (docs/06 `post_debrief`,
    06-conventions and docs/09, 2026-11-02 KBN-65) — and both asks sit below, before
    this transaction writes any part of the routing. That placement is the point of
    the card: one transaction holds the report and the routing, so a report refused
    for its pointers writes no attempt close, no `attempt.debriefed` row, no stage
    move, no `infra-fix` card, no `blocked_by` link, no flag and no budget bump, and
    the attempt stays `leased` with its lease still live. Nothing is truncated, and
    the same `attempt_id` files the debrief again with a `pointers` that fits, which
    is when the routing lands.

    The card move is attributed to whoever produced the attempt, because that
    actor owns the lease the routing releases; the posting actor may be another
    human re-debriefing an old row. An agent is not that exception (docs/06 amendment):
    filing a debrief for someone else's attempt would route that card on a failure the
    other session never reported, so it answers `NOT_LEASE_HOLDER`.

    Like every close the holder files itself, this one settles the producer and the card
    it worked on (docs/05 "The close ends the working state"), through the same function
    `complete` calls and in this same transaction — so the settle is not a second
    transaction beside the routing, and nothing waits for the sweep to finish the job:
    the sweep reads rows still `leased`, and this row is `failed` the moment it closes.
    The settle changes no part of the routing above it: the destination, the `infra-fix`
    card and its `blocked_by` link, the `needs_human` flag and the budget bump are the
    docs/02 table and nothing else.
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
    if actor_id is not None and actor_id != attempt.actor_id:
        caller_level = await level_of(conn, project_id=card.project_id, actor_id=actor_id)
        if caller_level is not None:
            raise reject(
                NOT_LEASE_HOLDER,
                f"attempt {attempt.id} was produced by {attempt.actor_id}; "
                f"only a human re-debriefs an older row",
                details={"owner": attempt.actor_id, "caller": actor_id},
            )
    settings = await resolve(conn, card.project_id)
    require_tokens("attempt.summary", summary, settings.limits.debrief_summary_tokens)
    # The `summary` cap above is untouched by this card; what joins it is the pair of
    # asks the close already holds for `attempts.pointers` (docs/06 `post_debrief`,
    # 06-conventions, docs/09 — 2026-11-02 KBN-65). Same column, so the same rules and
    # the same names: `_require_object` is the very function `complete` calls, and the
    # width is the existing `limits.card_payload_tokens` under the existing subject
    # `attempt.pointers` — no new setting key, and no second subject name for one
    # column, which is how two writes of it would drift. Both asks run **here**, before
    # `close_attempt` and before every routing side effect below, because the report and
    # the routing are one transaction: a report refused for its pointers survives as
    # nothing at all, and the attempt keeps its live lease so the same `attempt_id` can
    # file again. Nothing is ever truncated.
    _require_object("pointers", pointers)
    fields: dict[str, Any] = {
        "outcome": "failure",
        "failure_class": failure_class,
        "summary": summary,
    }
    if suggestion is not None:
        fields["suggestion"] = suggestion
    if pointers is not None:
        # Measured on the JSON text the column would hold, the same form and the same
        # measure the sibling subjects in `complete` are measured on.
        blob = json.dumps(pointers, ensure_ascii=False)
        require_tokens("attempt.pointers", blob, settings.limits.card_payload_tokens)
        fields["pointers"] = blob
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
    # The settle every close the holder files itself makes (docs/05 "The close ends the
    # working state"), the same function `complete` calls, in this same transaction as the
    # close above and the routing beside it. It runs last so the routing keeps the order it
    # was written in: destination, `infra-fix` and its link, `needs_human`, the budget bump
    # — the docs/02 table — and then the producer and the mirror settle.
    await _settle_close(conn, card=card, producer_id=mover)
    return await find_attempt(conn, attempt.id)


async def _open_infra_fix(conn, *, project_id: str) -> CardRow | None:
    """An open (not `done`) infra-fix card in this project, if one exists.

    docs/02 says one infra-fix card is enough: the routing reuses it instead of
    writing a pile of identical cards.

    Asking that question means reading a stored JSON column once per row, which makes
    this a **scan** in the sense docs/06 06-conventions states (KBN-50, widened for
    this lookup on 2026-11-02 by KBN-59): so it runs through `ScanColumns`, and an
    unreadable `labels` answers `MALFORMED_COLUMN` naming every row the lookup
    **reached** — never a `JSONDecodeError` out of here. The refusal propagates to
    `post_debrief`, which is what leaves none of the escalation written: the attempt
    stays open with its lease live, so the same report can be filed again once the
    column is re-typed (docs/06 `post_debrief`).

    The early `return` is the ruling, not an oversight: finding one is a complete
    answer, so damage further down a queue the lookup never reached does not refuse
    the escalation — and the doc says "the rows the lookup reached", never "every card
    in the project", to match. Reading the whole project before deciding is the
    alternative this card recorded and did not build.
    """

    scan = ScanColumns()
    for row in await list_stage(conn, project_ref=project_id):
        labels = scan.parse("labels", row.labels, card_key=row.key)
        if labels is None:
            continue
        if INFRA_FIX_LABEL in labels and row.stage != "done":
            return row
    scan.refuse()
    return None


async def release(
    conn,
    *,
    attempt_ref: str,
    actor_id: str,
    reason: str,
) -> AttemptRow:
    """A human releases a live lease by hand: `abandoned`, audited, and still
    counted as a failure (docs/03-notes). The card returns to `ready`, the
    assignee mirror is cleared, and the producer settles through the same
    `_settle_close` the two closes call (docs/05 "The close ends the working
    state", beside its moment 2): `idle` unless it holds a lease that is still
    live on a card other than the released one. Agents have no such power.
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
    # The settle every path that ends an attempt makes (docs/05 "The close ends the
    # working state", and the hand `release` sentence beside its moment 2): the one
    # function the two closes call, so the release asks the liveness question like
    # they do and the paths cannot disagree about a lease that is still live.
    await _settle_close(conn, card=card, producer_id=attempt.actor_id)
    return await find_attempt(conn, attempt.id)


async def expire_leases(conn) -> list[AttemptRow]:
    """Housekeeping sweep (docs/03-notes, docs/05-leases): expired leases become
    `status=expired`, get the auto `timeout` debrief written **onto the row** they close —
    `failure_class` and `summary`, the text read from `guidance.timeout_debrief` so no
    service holds a literal — the card returns to `ready` with the assignee cleared, and
    the agent goes offline. Runs on the server tick (`housekeeping.tick_s`), which is the
    only closure backstop while the runner wrapper does not exist (docs/05-mvp).

    The row is the fact and the feed is its copy, not the other way round (docs/04
    "Attempt debrief", docs/09-enforcement): `get_card` renders its "Previous attempts"
    section from the `attempts` columns, so a swept debrief that lived only in the
    `attempt.debriefed` / `attempt.expired` rows was invisible to the attempt that
    followed — the next query that wants debriefs would have lost it. `outcome` stays NULL,
    the one column docs/03-notes excuses for these rows, and the budget's status leg
    (`attempts.models.COUNTED_STATUSES`) counts the row precisely because it carries no
    verdict: the sweep invents no outcome to make the second leg fire.
    """

    processed: list[AttemptRow] = []
    for row in await dead_leases(conn):
        card = await find_card(conn, row.card_id)
        settings = await resolve(conn, card.project_id)
        # One value, written once and copied once: the columns the next session reads
        # through `get_card` and `get_attempts`, and the feed row that restates it.
        summary = settings.guidance.timeout_debrief
        await close_attempt(
            conn,
            attempt_id=row.id,
            status="expired",
            fields={
                "failure_class": FAILURE_CLASS_TIMEOUT,
                "summary": summary,
            },
        )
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
                "summary": summary,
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


async def next_task(
    conn,
    *,
    project_ref: str,
    actor_id: str,
    domains: list[str] | None = None,
) -> tuple[CardRow, AttemptRow]:
    """`next_task` (docs/05-pickup): the server selects, then atomically claims —
    one call, one transaction, so the returned card is already leased.

    docs/06 lets the caller ask for a domain (`{project?, domains?}`): the request
    narrows the actor's own domains, never widens them — an actor restricted to
    `code` asking for `docs` gets an empty queue, not a docs card.

    docs/05-pickup also puts the actor's lease cap in that filter list, not in the
    refusal list: an agent already holding `max_concurrent_attempts` live leases is
    simply not offered a card, so it answers the plain `NO_TASK` an empty queue
    answers. A pick that named no card has nothing to refuse; `BUDGET` belongs to
    `claim_task`, which named one.
    """

    project = await find_project(conn, project_ref)
    level = await level_of(conn, project_id=project.id, actor_id=actor_id)
    held = await domains_of(conn, project_id=project.id, actor_id=actor_id)
    # An empty `held` means the actor is unrestricted; either way a caller's request
    # narrows the queue and never widens it, and an intersection that comes out empty
    # is an empty queue, not "unrestricted" (`pickable` reads empty as no filter).
    allowed = held
    if domains:
        allowed = [d for d in held if d in domains] if held else list(domains)
    if domains and not allowed:
        raise reject(
            NO_TASK,
            f"the requested domains {sorted(domains)} are outside the actor's {sorted(held)}",
            details={"project": project.name, "level": level, "requested": sorted(domains)},
        )
    # The pause exclusion (docs/08 Agents: "pause (excluded from `next_task`)";
    # KBN-91): a paused actor is not offered a card — the capacity-filter shape
    # below, the plain `NO_TASK` an empty queue answers, never a refusal of the
    # queue caller. The exclusion bites where the runner loop polls (`next_task`);
    # the manual variant `claim_task` names its card and the docs name no
    # exclusion there — the card's recorded narrower reading. Humans carry no
    # agents row (`find_agent` is None), so the filter never fires for them.
    agent = await find_agent(conn, actor_id=actor_id)
    paused = agent is not None and agent.status == "paused"
    # Capacity filters the offer rather than refusing it (docs/05-pickup): an agent at its
    # cap sees an empty queue, and so answers the same `NO_TASK` an empty queue answers —
    # the refusal below, not `BUDGET`. A human has no worker-side cap (`lease_cap is None`),
    # so the filter never runs for them and the queue stays the queue.
    held_leases, lease_cap = await _live_leases(conn, actor_id=actor_id)
    rows = (
        await pickable(conn, project_id=project.id, level=level, domains=allowed or None)
        if not paused
        and (lease_cap is None or has_room(ACTOR_LEASES_SUBJECT, held_leases, lease_cap))
        else []
    )
    if not rows:
        raise reject(
            NO_TASK,
            f"no card in project {project.name} is available to this actor",
            details={"project": project.name, "level": level},
        )
    return await claim(conn, card_ref=rows[0].id, actor_id=actor_id)


async def history(conn, *, card_ref: str, limit: int | None = None) -> list[AttemptRow]:
    """Debrief history for archaeology (docs/06 `get_attempts`), newest first.

    Since KBN-60 this read is a **scan** in the docs/06 06-conventions sense: it
    consults `verification_results` once per attempt row, so one attempt holding
    text that will not parse refuses the **whole** history, and the guard runs
    over **every** row of the named card **before** any `limit` cut — damage
    outranks a cut, so `--limit 1` hides nothing and answers the same refusal an
    uncut read answers. No partial history and no empty list stand in for rows
    the board could not read. The cut therefore happens here rather than in SQL,
    which is what that order costs; the set it reads is one card's attempts, and
    the scan never reaches another card's rows.

    On 2026-11-02 (KBN-63) the scan's **radius** widened and its membership did
    not: this read now consults **three** attempt columns per row —
    `verification_results`, `pointers` and `usage` — because the history carries
    the latter two out to the caller (docs/06 `get_attempts`), and a read that
    hands over a blob has to be able to read it. One scan, one refusal, one
    pair-list: damage in any of the three columns of any attempt of this card
    answers the same `MALFORMED_COLUMN` naming `card`, `column` and `attempt`,
    and no second guard, second code or partial history was added for the two
    new columns. Wrong *kind* stays as open as it was for the report column: no
    `attempts` column is declared in `cards.columns.COLUMN_SHAPES`, so this scan
    collects the parse half only.

    The doors answer the history through `history_items` beside this scan (KBN-54): the
    scan refuses and cuts here, the one caller-facing item is built there, and no
    transport builds its own view of it.
    """

    card = await find_card(conn, card_ref)
    rows = list(await for_card(conn, card_id=card.id))
    scan = ScanColumns()
    for row in rows:
        for column, stored in (
            ("verification_results", row.verification_results),
            ("pointers", row.pointers),
            ("usage", row.usage),
        ):
            scan.parse_attempt(
                column,
                stored,
                card_key=card.key,
                attempt_id=row.id,
            )
    scan.refuse()
    return rows if limit is None else rows[:limit]


async def history_items(conn, *, card_ref: str, limit: int | None = None) -> list[dict[str, Any]]:
    """The debrief history as one caller-facing item per attempt (docs/06 `get_attempts`).

    KBN-54 (2026-12-13) settled what the history answers: **one caller-facing item, one
    field set, answered the same at every door that answers the history**. This function is
    that one place — the MCP door's `get_attempts`, the terminal's `attempt history` and the
    REST sibling `GET /cards/{key}/attempts` all answer from this call, and no transport
    builds its own view of the item (the `get_comments` pattern, docs/06). The field set is
    the nine keys docs/06's row names, and it is named there once: `attempt`, `actor`,
    `status`, `outcome`, `failure_class`, `summary`, `verification_results`, `pointers`,
    `usage`. The terminal's projection used to carry no `summary`; that asymmetry is the
    sentence this card amends, and the REST route used to answer the whole row.

    The scan is `history`'s and stays ahead of this projection: it consults the three stored
    columns of every attempt row of the named card **before** any `limit` cut, and one row
    whose text will not parse refuses the whole history `MALFORMED_COLUMN` naming `card`,
    `column` and `attempt` (docs/06-conventions, KBN-60, widened to three columns by
    KBN-63). What this projection does is **copy**, on the rules docs/06's row names: the
    stored text goes through `reported_items` and `reported_object` — an item answers the
    keys it was stored with, a stored verdict is not re-judged to agree with the outcome,
    stored order is kept, and an object that reported nothing answers the `{}` docs/03
    declares as that column's default. Aligning the projection re-judges, sorts or
    de-duplicates nothing a row stored.
    """

    card = await find_card(conn, card_ref)
    rows = await history(conn, card_ref=card_ref, limit=limit)
    return [
        {
            "attempt": row.id,
            "actor": row.actor_id,
            "status": row.status,
            "outcome": row.outcome,
            "failure_class": row.failure_class,
            "summary": row.summary,
            "verification_results": reported_items(
                row.verification_results,
                card_key=card.key,
                attempt_id=row.id,
            ),
            "pointers": reported_object(
                "pointers",
                row.pointers,
                card_key=card.key,
                attempt_id=row.id,
            ),
            "usage": reported_object(
                "usage",
                row.usage,
                card_key=card.key,
                attempt_id=row.id,
            ),
        }
        for row in rows
    ]


def reported_items(
    stored: str, *, card_key: str, attempt_id: str
) -> list[dict[str, Any]]:
    """The verification report one attempt stored (docs/03 `attempts.verification_results`).

    One function turns the stored text into the stored items, and the one history read
    calls it for every door (docs/06 `get_attempts`): the parse is shared and so is the
    projection (KBN-54) — one caller-facing item, one field set, built in
    `attempts.service.history_items` — so one attempt cannot mean two things depending on
    which door a client read it through.

    The read is a **copy**, not a repair. An item answers exactly the keys it was
    stored with, so an item with no `output_ref` reads back carrying no such key —
    filling it with `""` would claim the command produced no output where the stored
    row says nobody recorded one, and `null` would be a third thing nobody reported.
    Stored order is kept, repeats included: nothing is sorted, de-duplicated or
    re-run, and a reported `ok: false` stays `false` even on an attempt whose
    `outcome` is `success`. A report that contradicts a verdict is evidence a
    reviewer needs to see as it stands, so the read re-judges nothing.

    Shape belongs to the write path: `complete` reads every item at both doors before
    the row closes (docs/06-conventions) and is the only writer of this column, so the
    read asks nothing of the text beyond parsing it — no read-side shape check, no cap,
    no defaulting. But the parse it runs is the guarded one (docs/06-conventions,
    KBN-60): text that will not parse answers `MALFORMED_COLUMN` naming the `card`, the
    `column` and the `attempt`, at either door, and never leaves the door holding a
    `JSONDecodeError`. `history` above has already scanned these same rows for that
    refusal before any cut, so a caller of this function normally reaches it on rows the
    scan read clean; the names are passed in because a refusal has to be answerable
    wherever it fires, not because a caller is expected to provoke it here. The
    `review_queue` entry gate reads the column itself (docs/02-rules) and is not this
    function's caller; since KBN-60 it reads it through the same guard, and the pair is
    a copy of the same one fact.
    """

    items: list[dict[str, Any]] = parse_attempt_column(
        "verification_results", stored, card_key=card_key, attempt_id=attempt_id
    )
    return items


def reported_object(
    column: str, stored: str, *, card_key: str, attempt_id: str
) -> Any:
    """One of the two pointer objects an attempt reported (docs/03 `attempts.pointers`,
    `attempts.usage`), added 2026-11-02 (KBN-63) as the sibling of `reported_items`.

    Added the same way, for the same reason, at the same place: the one history read calls
    this function for every door, so **the parse is shared and so is the projection**
    (KBN-54) and one attempt cannot mean two things depending on which door a client read
    it through (docs/06 `get_attempts`). No transport holds a parse of its own, and none
    holds a default.

    The read is a **copy**, exactly as its sibling's. An object answers the keys it was
    stored with, in stored order: nothing is added to complete the key set docs/04 sketches
    for these columns, and nothing is dropped from it. An attempt that reported neither
    reads back the `{}` docs/03 declares as each column's default — the model stores both
    columns `NOT NULL` with that default — never `""` and never `null`, because an empty
    string would be text the next read cannot parse and a null would be a fact nobody
    reported. The inner keys are asked nothing here, because they are asked nothing at the
    write either: docs/06 says the door asks the **outer kind** and no more, and whether
    those keys are a grammar at all is KBN-64's open question.

    `Any` rather than `dict` on purpose: no `attempts` column carries a declared kind in
    `cards.columns.COLUMN_SHAPES`, so a wrong-*kind* blob planted below both doors is the
    open question docs/06 records (KBN-56, KBN-60), not something this read re-types into
    an answer the next card may design differently. Text that will not parse is refused by
    name — `MALFORMED_COLUMN` carrying `card`, `column` and `attempt` — through the guarded
    parse, and `history` above has scanned all three columns of every row it returned
    before any cut, so a door normally reaches this on rows the scan read clean. The names
    are passed because a refusal must be answerable wherever it fires.
    """

    return parse_attempt_column(
        column, stored, card_key=card_key, attempt_id=attempt_id
    )



async def agent_stats(conn, *, project_id: str, actor_id: str) -> dict[str, Any]:
    """Per-agent stats (docs/08 Agents: "Per-agent stats", KBN-86).

    The four facts docs/08 names, computed from the rows as they stand:

    * `completed` / `failed` — the attempt rows whose `status` is `completed`
      or `failed`: two of the five values docs/03-notes lists for the row's
      life. `leased`, `abandoned` and `expired` rows are neither, and the
      count renders the column as it stands — the budget's counted set
      (`COUNTED_STATUSES`: failed, expired, abandoned) is docs/02's budget
      rule, not this page's field; docs/08 names "completed/failed", the
      row's life status.
    * `failure_classes` — the histogram of the `failure_class` column over
      the agent's rows: the classes the rows carry, counted, sorted by name.
      A class no row carries is absent, not zero — the histogram counts what
      the rows hold. (A swept row carries `timeout` while its `status` is
      `expired`: the histogram reads the class column, the counts read the
      status column — the columns as they stand.)
    * `input_tokens` / `output_tokens` / `cost_usd` — the sum over the
      agent's rows of the keys docs/03 declares for `attempts.usage`.
    * `divergence` — the count docs/07's gate surfaces: the `review.done`
      events with verdict `fail` whose reviewed attempt this agent produced.
      The derivation is the card's one narrow recorded reading (filing
      picture 5): the same attribution shape `failures_at_level` uses —
      `payload.attempt_id` → the reviewed attempt → its producer — keyed by
      the agent's actor id instead of its level: "fail verdicts against the
      agent's own produced attempts." The feed read is the project's (the
      route is project-scoped), and the verdict word follows the counting
      query's own (`failures_at_level` reads `payload.verdict == "fail"`;
      the vocabulary is named once in `reviews.service`, which this module
      may not import — the import would be circular).

    **The usage scan** (the recorded reading, filing picture 4): this read
    **is** a scan in the docs/06 06-conventions sense. It consults `usage`
    once per row over the agent's rows, so one row whose stored text will not
    parse refuses the **whole** read `MALFORMED_COLUMN` through the same
    `ScanColumns` guard the history read uses — never a partial sum, and no
    second guard or code for the summing read. The wrong-kind half of the
    trigger stays where KBN-56 left it: no `attempts` column is declared in
    `COLUMN_SHAPES`, so a stored value that parses cleanly but is not the
    object docs/03 declares for `usage` is not collected by the scan (the
    history read's settled copy behavior stands untouched), and the sum
    below reads the object's keys when the value is a mapping — a value that
    parses to another kind carries no key of the object, and adds nothing.
    The inner keys' grammar is KBN-64's open question (the write path asks
    the outer kind only): a value that is not a real number carries no count
    to add — `bool` is excluded before the numbers, the `kind_word`
    precedent — and that edge is recorded, not answered.

    The actor is resolved through the actors module's named read first: an id
    no actor answers is `UNKNOWN_ACTOR`, the board's named code for an
    unknown id (the `/attempts/{ref}` precedent). The read gates no kind and
    no membership: the registry lists agents and the page reads stats for
    those, but the stats over an actor's attempts are that actor's attempt
    facts — a human's claims are attempts too (docs/08's human claim) — and
    they answer as they stand.
    """

    who = await actor_of(conn, actor_id)
    rows = await for_actor_in_project(conn, actor_id=who.id, project_id=project_id)
    completed = 0
    failed = 0
    classes: dict[str, int] = {}
    scan = ScanColumns()
    usages: list[Any] = []
    for row, card_key in rows:
        if row.status == "completed":
            completed += 1
        elif row.status == "failed":
            failed += 1
        if row.failure_class is not None:
            classes[row.failure_class] = classes.get(row.failure_class, 0) + 1
        usages.append(
            scan.parse_attempt("usage", row.usage, card_key=card_key, attempt_id=row.id)
        )
    # The scan's one refusal for every damaged row it read, before any sum:
    # a damaged `usage` column refuses the whole read, never a partial sum.
    scan.refuse()

    totals: dict[str, int | float] = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    for usage in usages:
        if not isinstance(usage, Mapping):
            # Not the object docs/03 declares for `usage`: KBN-56's open edge
            # for attempts columns, recorded above — the scan does not collect
            # it and the sum adds no key it does not hold.
            continue
        for key in totals:
            value = usage.get(key)
            if isinstance(value, bool):
                continue  # the kind_word precedent: a boolean is not a number
            if isinstance(value, int | float):
                totals[key] += value

    divergence = 0
    for event in await feed(conn, project_id=project_id, type_in={"review.done"}):
        if event.payload.get("verdict") != "fail":
            continue
        reviewed = await attempt_find(conn, str(event.payload.get("attempt_id", "")))
        if reviewed is None:
            continue
        if reviewed.actor_id != who.id:
            continue
        divergence += 1

    return {
        "completed": completed,
        "failed": failed,
        "failure_classes": dict(sorted(classes.items())),
        "input_tokens": totals["input_tokens"],
        "output_tokens": totals["output_tokens"],
        "cost_usd": totals["cost_usd"],
        "divergence": divergence,
    }


def _zero_usage_totals() -> dict[str, int | float]:
    """The three sums docs/08's Costs wording names — cost and tokens — at zero:
    the per-agent stats' own totals dict (KBN-86), reused cut for cut.
    `seconds` is not part of the wording and joins no cut here."""

    return {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}


def _usage_sums(usage: Any) -> dict[str, int | float]:
    """One attempt's `usage` object summed into the three keys, with the
    KBN-86 `agent_stats` precedent's edges EXACTLY (the recorded reading,
    filing picture 2): a usage that is not a Mapping is skipped — KBN-56's
    recorded edge for attempts columns, the scan collects no wrong-kind value,
    so it adds nothing; a bool is excluded before the numbers (the `kind_word`
    precedent — in Python it is a subclass of `int`, to the row it is a
    boolean); int|float add. The inner keys' grammar is KBN-64's open question
    (the write path asks the outer kind only): a value that is not a real
    number carries no count to add, and that edge is recorded, not answered."""

    sums = _zero_usage_totals()
    if not isinstance(usage, Mapping):
        return sums
    for key in sums:
        value = usage.get(key)
        if isinstance(value, bool):
            continue  # the kind_word precedent: a boolean is not a number
        if isinstance(value, int | float):
            sums[key] += value
    return sums


async def cost_dashboard(conn, *, project_id: str) -> dict[str, Any]:
    """The costs dashboard's reads (docs/08 Costs, KBN-90), in one body:
    cost and tokens per project, per agent and per card, over time, and the
    top cards by tokens.

    The cuts, and the readings each rests on (each named in the KBN-90 card
    comment — the narrower reading where docs/08's sentence admits more than
    one):

    * `totals` — the per-project cut: every attempt row of the project's
      cards summed as they stand. Every read here is project-scoped and the
      UI serves one project at a time, so the per-project cut IS the read on
      the project itself; cross-project totals are not named by M4 (they are
      10-candidates' budget-caps/kill-switch item, post-M5).
    * `agents` — the per-agent cut: grouped by every actor the project's
      attempts name, in name order (the registry precedent). Rows answer as
      they stand and the read gates no kind — a human's claim is an attempt
      too (docs/08's human claim), and the KBN-86 stats precedent made the
      same refusal to gate. Each row carries the actor's id and the name the
      actors module's read answers (`actor`), so the page says the agent by
      the name the registry says it by.
    * `cards` — the per-card cut AND the top-cards answer in one list: the
      metric docs/08's purpose clause needs ("finds the tasks that keep
      failing — prime candidates for re-spec") is tokens, read as the sum of
      `input_tokens` and `output_tokens` per card, ordered DESCENDING by that
      sum, ties by card key (deterministic). No limit: a limit would be a
      magic number, and no config key joins with this card — the ordering IS
      the top-cards answer, the head of the list is the re-spec candidates,
      and a card no attempt touched answers no row (the cut groups attempts;
      there is nothing to sum behind it).
    * `by_day` — the over-time cut: one grouping, by day on the attempt's own
      stamp. `started_at` is the always-present candidate (`ended_at` is
      nullable, docs/03); the day key is its ISO-date prefix — the stamp's
      own format (`core.dtime.STAMP_FORMAT`) carries the UTC offset, so the
      prefix is the UTC day, and lexicographic day order is chronological.
      docs/08 names one grouping ("over time"), and a per-agent/per-card
      cross-product body is wider than the sentence: the per-agent and
      per-card cuts answer totals, the day series answers the project.

    **The usage scan** (the recorded reading, filing picture 2): this read
    **is** a scan in the docs/06 06-conventions sense, exactly as KBN-86's
    `agent_stats` is — it consults `usage` once per row over the project's
    rows, so one row whose stored text will not parse refuses the **whole**
    read `MALFORMED_COLUMN` through the same `ScanColumns` guard, `refuse`
    called before any sum: never a partial aggregate, no silent skip beyond
    the recorded edges, and no second guard or code for the summing read. The
    wrong-kind half of the trigger stays where KBN-56 left it: no `attempts`
    column is declared in `COLUMN_SHAPES`, so a stored value that parses
    cleanly but is not the object docs/03 declares for `usage` is not
    collected by the scan, and `_usage_sums` adds no key a non-Mapping does
    not hold. The sums answer over EVERY attempt row of the project's cards
    as they stand — the precedent sums every row's usage, and a live lease's
    usage is the column's `{}` default, which adds nothing.

    The door that answers this is the single-door family (the filing's
    narrower candidate, recorded in the KBN-90 comment): one GET,
    `GET /projects/{ref}/costs` on the attempts router — the module that owns
    `attempts.usage`, the KBN-86 stats door's placement precedent — one body,
    the four cuts above.
    """

    rows = await for_project(conn, project_id=project_id)
    scan = ScanColumns()
    entries: list[tuple[AttemptRow, str, Any]] = []
    for row, card_key in rows:
        usage = scan.parse_attempt("usage", row.usage, card_key=card_key, attempt_id=row.id)
        entries.append((row, card_key, usage))
    # The scan's one refusal for every damaged row it read, before any sum:
    # a damaged `usage` column refuses the whole read, never a partial sum
    # (the KBN-86 precedent, exactly).
    scan.refuse()

    totals = _zero_usage_totals()
    by_actor: dict[str, dict[str, int | float]] = {}
    by_card: dict[str, dict[str, int | float]] = {}
    by_day: dict[str, dict[str, int | float]] = {}
    for row, card_key, usage in entries:
        sums = _usage_sums(usage)
        day = row.started_at[:10]  # the ISO-date prefix: the stamp's own UTC day
        for bucket in (
            totals,
            by_actor.setdefault(row.actor_id, _zero_usage_totals()),
            by_card.setdefault(card_key, _zero_usage_totals()),
            by_day.setdefault(day, _zero_usage_totals()),
        ):
            for key in bucket:
                bucket[key] += sums[key]

    agents: list[dict[str, Any]] = []
    for actor_id, sums in by_actor.items():
        who = await actor_of(conn, actor_id)
        agents.append({"actor_id": actor_id, "name": who.name, **sums})
    agents.sort(key=lambda entry: str(entry["name"]))

    cards: list[dict[str, Any]] = [
        {"card": card_key, **sums} for card_key, sums in by_card.items()
    ]
    # The top-cards ordering: tokens (input + output) descending, ties by card
    # key — the recorded reading above, the one list that answers both cuts.
    cards.sort(
        key=lambda entry: (
            -(entry["input_tokens"] + entry["output_tokens"]),
            str(entry["card"]),
        )
    )

    days: list[dict[str, Any]] = [
        {"day": day, **sums} for day, sums in sorted(by_day.items())
    ]

    return {"totals": totals, "agents": agents, "cards": cards, "by_day": days}
