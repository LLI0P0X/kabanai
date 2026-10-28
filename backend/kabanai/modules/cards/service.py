"""Rules for cards and card links (docs/02 lifecycle, docs/04 card spec).

This module owns every write to `cards` and `card_links`. Reads that belong to
another module (is a lease live? what branch state was reported?) go through
that module's repo layer, which holds no rules — the write still belongs to
`cards`.

docs/02 draws the state machine as art; this table restates it, so "legal move"
is enumerable rather than inferred — the docs name no stage this table omits.
Level gates (the docs/02 stage table) apply to agents; humans are gated by the
roles docs/02 and docs/05 name instead, because humans carry no level.

Caps name settings keys: `limits.title_chars` on the title, `limits.description_words`
on the description, and `limits.card_payload_tokens` on the *rendered* payload —
the text docs/04 "Agent-facing payload" shows, section labels included, inlined
debriefs included — so the cap counts what an agent receives, not the fields
behind it (docs/04 amendment records this measurement).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ...core.errors import (
    CONFLICT,
    ILLEGAL_MOVE,
    LEVEL_REQUIRED,
    NOT_LEASE_HOLDER,
    STALE_LEASE,
    UNKNOWN_CARD,
    reject,
)
from ...core.limits import require_chars, require_tokens, require_words
from ...core.tokens import hash_token
from ...events.bus import publish
from ..actors.service import actor as actor_row
from ..actors.service import level_of, role_of
from ..attempts.models import AttemptRow
from ..attempts.repo import (
    for_card,
    latest_attempt,
    live_lease,
)
from ..gitops.repo import branch_rows
from ..projects.service import find_project, next_card_number, resolve
from .events import MODULE
from .models import (
    FLAG_KEYS,
    FLAG_VALUE_KEYS,
    LINK_TYPES,
    MIN_LEVEL_DEFAULT,
    PRIORITY_DEFAULT,
    PRIORITY_MAX,
    PRIORITY_MIN,
    RISK_LEVELS,
    STAGE_DEFAULT,
    STAGES,
    CardRow,
    LinkRow,
)
from .repo import (
    delete_link,
    find,
    insert_card,
    insert_link,
    links_of,
    list_cards,
    open_ids,
    write_fields,
)

STAGE_ORDER = ("backlog", "refinement", "ready", "in_progress", "review_queue", "in_review", "done")

LEGAL_MOVES: Mapping[str, frozenset[str]] = {
    "backlog": frozenset({"refinement"}),
    "refinement": frozenset({"ready", "done"}),
    "ready": frozenset({"in_progress"}),
    "in_progress": frozenset({"ready", "refinement", "review_queue"}),
    "review_queue": frozenset({"in_review"}),
    "in_review": frozenset({"ready", "done"}),
    "done": frozenset(),
}

UPDATABLE = frozenset(
    {
        "title_en",
        "description_en",
        "i18n",
        "acceptance",
        "verification",
        "context_pointers",
        "docs_notes",
        "labels",
        "priority",
        "min_level",
        "domain",
        "branch",
    }
)
REVIEWER_ROLES = frozenset({"owner", "maintainer"})
CARD_LEVEL_ONE_FIELDS = frozenset({"context_pointers", "labels"})
#: Columns docs/04 declares as JSON; they are stored as text, so a raw read hands
#: back the structure, not a string an agent would have to parse again.
JSON_COLUMNS = frozenset(
    {"acceptance", "verification", "context_pointers", "labels", "flags", "i18n"}
)


def _items(value: str) -> list:
    """A JSON-list column read as its items (the columns hold JSON as text)."""

    return json.loads(value)


def _pointer(pointer: dict) -> str:
    """docs/04 `CONTEXT`: `path (note)`; the note is what earns its comma."""

    note = pointer.get("note")
    return f"{pointer['path']} ({note})" if note else str(pointer["path"])


def _criterion(criterion: dict) -> str:
    """docs/04 `ACCEPTANCE`: `a1: ... (verify=test)`."""

    text = f"{criterion['id']}: {criterion['text']}"
    verify = criterion.get("verify")
    return f"{text} (verify={verify})" if verify else text


def _command(step: dict) -> str:
    """docs/04 `VERIFICATION`: `$ cmd && $ cmd`."""

    return f"$ {step['cmd']}"


def _debrief_line(debrief: AttemptRow) -> str:
    """docs/04 "Previous attempts": verdict, summary, transcript pointer.

    The verdict is the debrief's own words — `outcome` and `failure_class` —
    never a re-derived guess; a row that closed without a verdict (an expired
    lease whose auto debrief lives in the event feed) renders what it has.
    """

    verdict = "/".join(part for part in (debrief.outcome, debrief.failure_class) if part)
    transcript = json.loads(debrief.pointers).get("transcript")
    tail = f"  (transcript: {transcript})" if transcript else ""
    return f"  [{verdict}] {debrief.summary or ''}{tail}"


def _payload_lines(row: Mapping[str, Any], *, key: str, blockers: list[str]) -> list[str]:
    """One card rendered as docs/04 "Agent-facing payload" shows it.

    The flat text form is intentional there (cheaper for the model than raw
    JSON, harder to misparse), so it is also what `limits.card_payload_tokens`
    measures: the cap counts the section labels, the header and the blockers
    line, because that is the text an agent receives. `BLOCKERS: none` is
    rendered even when empty — docs/04 shows it, and an agent must not have to
    tell "no blockers" from "this renderer forgot the section".
    """

    lines = [
        f"CARD {key} [{row['stage']}] domain={row['domain']} "
        f"priority=P{row['priority']} min_level={row['min_level']}",
        f"TITLE: {row['title_en']}",
        f"DESCRIPTION: {row['description_en']}",
    ]
    if row["docs_notes"]:
        lines.append(f"DOCS: {row['docs_notes']}")
    pointers = _items(row["context_pointers"])
    if pointers:
        lines.append("CONTEXT: " + ", ".join(_pointer(pointer) for pointer in pointers))
    acceptance = _items(row["acceptance"])
    if acceptance:
        lines.append("ACCEPTANCE: " + " | ".join(_criterion(item) for item in acceptance))
    verification = _items(row["verification"])
    if verification:
        lines.append("VERIFICATION: " + " && ".join(_command(step) for step in verification))
    if row["branch"]:
        lines.append(f"BRANCH: {row['branch']}")
    lines.append(f"BLOCKERS: {', '.join(blockers) if blockers else 'none'}")
    return lines


def _payload_text(
    row: Mapping[str, Any],
    *,
    key: str,
    blockers: list[str],
    debriefs: list[AttemptRow],
) -> str:
    """The whole agent payload: the card's own lines plus the inlined history."""

    lines = _payload_lines(row, key=key, blockers=blockers)
    if debriefs:
        lines.append("PREVIOUS ATTEMPTS (latest first):")
        lines += [_debrief_line(debrief) for debrief in debriefs]
    return "\n".join(lines)


async def find_card(conn, ref: str) -> CardRow:
    found = await find(conn, ref)
    if found is None:
        raise reject(UNKNOWN_CARD, f"no card {ref}")
    return found


async def agent_level(conn, *, project_id: str, actor_id: str) -> int | None:
    """Levels gate agents only; humans carry no level (docs/05)."""

    who = await actor_row(conn, actor_id)
    if who.kind != "agent":
        return None
    return await level_of(conn, project_id=project_id, actor_id=actor_id)


async def create(
    conn,
    *,
    project_ref: str,
    actor_id: str,
    title: str,
    description: str = "",
    acceptance: list[dict] | None = None,
    verification: list[dict] | None = None,
    context_pointers: list[dict] | None = None,
    labels: list[str] | None = None,
    docs_notes: str | None = None,
    priority: int | None = None,
    min_level: int | None = None,
    domain: str | None = None,
    stage: str | None = None,
) -> CardRow:
    """Number + key mint with the `projects.card_seq` bump (docs/03-notes)."""

    project = await find_project(conn, project_ref)
    settings = await resolve(conn, project.id)
    require_chars("card.title", title, settings.limits.title_chars)
    require_words("card.description", description, settings.limits.description_words)
    if stage is not None and stage not in STAGES:
        raise reject(ILLEGAL_MOVE, f"stage must be one of {sorted(STAGES)}", legal=sorted(STAGES))
    if priority is not None and not PRIORITY_MIN <= priority <= PRIORITY_MAX:
        raise reject(
            ILLEGAL_MOVE,
            f"priority must be within {PRIORITY_MIN}..{PRIORITY_MAX}",
            details={"measured": priority},
        )
    if min_level is not None and min_level < MIN_LEVEL_DEFAULT:
        raise reject(ILLEGAL_MOVE, f"min_level must be at least {MIN_LEVEL_DEFAULT}")
    fields: dict = {
        "stage": stage if stage is not None else STAGE_DEFAULT,
        "priority": PRIORITY_DEFAULT if priority is None else priority,
        "min_level": MIN_LEVEL_DEFAULT if min_level is None else min_level,
        "domain": domain or settings.domain.default,
        "labels": json.dumps(labels or [], ensure_ascii=False),
        "flags": "{}",
        "description_en": description,
        "acceptance": json.dumps(acceptance or [], ensure_ascii=False),
        "verification": json.dumps(verification or [], ensure_ascii=False),
        "context_pointers": json.dumps(context_pointers or [], ensure_ascii=False),
        "docs_notes": docs_notes,
        "canonical_hash": hash_token(title + description),
    }
    number = await next_card_number(conn, project_id=project.id)
    key = f"{project.prefix}-{number}"
    # The number is minted before the cap check, so a refused create sits in the
    # same transaction as the bump and rolls back with it — the card sequence does
    # not skip a number the card that would have used it never got (docs/09: one
    # transaction per mutation). `branch` stays None: refinement sets it (docs/07).
    prospective = {**fields, "branch": None, "key": key, "title_en": title}
    require_tokens(
        "card.payload",
        _payload_text(prospective, key=key, blockers=[], debriefs=[]),
        settings.limits.card_payload_tokens,
    )
    row = await insert_card(
        conn,
        project_id=project.id,
        number=number,
        key=key,
        created_by=actor_id,
        title_en=title,
        fields=fields,
    )
    await publish(
        conn,
        module=MODULE,
        type="card.created",
        project_id=row.project_id,
        card_id=row.id,
        actor_id=actor_id,
        payload={
            "key": row.key,
            "number": number,
            "stage": row.stage,
            "min_level": row.min_level,
            "priority": row.priority,
            "domain": row.domain,
        },
    )
    return row


async def update(
    conn,
    *,
    card_ref: str,
    actor_id: str,
    fields: dict,
) -> CardRow:
    """Field edits through the whitelisted set, gated by the docs/06 level
    rules for `update_card`: an agent below the refiner level
    (`stage.refinement`) may edit only `context_pointers` and `labels`;
    `min_level` moves up for agents and only a human may lower it (which
    resets the budget window, so the move is audited as `card.escalated` too).
    """

    card = await find_card(conn, card_ref)
    unknown = sorted(set(fields) - set(UPDATABLE))
    if unknown:
        raise reject(
            ILLEGAL_MOVE,
            f"fields {unknown} are not editable here; stage moves through move_stage, "
            "flags through flag, the assignee mirror through claim",
            legal=sorted(UPDATABLE),
        )
    settings = await resolve(conn, card.project_id)
    level = await agent_level(conn, project_id=card.project_id, actor_id=actor_id)
    refiner = settings.stage.refinement
    if level is not None and level < refiner:
        too_high = sorted(set(fields) - set(CARD_LEVEL_ONE_FIELDS))
        if too_high:
            raise reject(
                LEVEL_REQUIRED,
                f"an agent at level {level} may edit only {sorted(CARD_LEVEL_ONE_FIELDS)}; "
                f"these fields need level {refiner}",
                legal=sorted(CARD_LEVEL_ONE_FIELDS),
                details={"fields": too_high},
            )
    escalated = "min_level" in fields and int(fields["min_level"]) != card.min_level
    if escalated and int(fields["min_level"]) < card.min_level and level is not None:
        raise reject(
            ILLEGAL_MOVE,
            f"agents raise min_level only; lowering {card.min_level} is a human move",
        )
    # What the card would look like if every field in this call landed: the cap
    # measures the *rendered* payload (the card's own history included, since an
    # over-cap card cannot be read back), so an edit that pushes a readable card
    # past `limits.card_payload_tokens` is refused, not left unreadable.
    merged = {**card.model_dump(mode="json"), **fields}
    if "title_en" in fields:
        require_chars("card.title", str(fields["title_en"]), settings.limits.title_chars)
    if "description_en" in fields:
        require_words(
            "card.description",
            str(fields["description_en"]),
            settings.limits.description_words,
        )
    require_tokens(
        "card.payload",
        _payload_text(
            merged,
            key=card.key,
            blockers=await blocker_keys(conn, card_id=card.id),
            debriefs=await debriefs(conn, card_ref=card.id),
        ),
        settings.limits.card_payload_tokens,
    )
    if "canonical_hash" not in fields and ("title_en" in fields or "description_en" in fields):
        fields["canonical_hash"] = hash_token(
            str(merged["title_en"]) + str(merged["description_en"])
        )
    await write_fields(conn, card.id, fields)
    await publish(
        conn,
        module=MODULE,
        type="card.updated",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"fields": sorted(fields)},
    )
    if escalated:
        await publish(
            conn,
            module=MODULE,
            type="card.escalated",
            project_id=card.project_id,
            card_id=card.id,
            actor_id=actor_id,
            payload={
                "from_level": card.min_level,
                "to_level": int(fields["min_level"]),
                "failures": 0,
            },
        )
    return await find_card(conn, card.id)


async def set_assignee(conn, *, card_id: str, actor_id: str | None) -> None:
    """The `assignee_actor_id` mirror (docs/03-notes): the attempt row is
    authoritative, this column is rendering convenience, written by claims."""

    await write_fields(conn, card_id, {"assignee_actor_id": actor_id})


async def flag(
    conn,
    *,
    card_ref: str,
    actor_id: str,
    set: dict | None = None,
    clear: list[str] | None = None,
) -> CardRow:
    """`needs_human`, `risk`, `suggest_split` are flags, never stages (docs/02).

    docs/06 lets `flag_card` also carry `blocked_by: card_key`; blocked is a link,
    not a flag, so that key is routed to `link` (and audited as `card.linked`)
    instead of landing in the `flags` column. Clearing `needs_human` is a human
    decision: an agent may not silence the escalation signal raised on its behalf.
    """

    card = await find_card(conn, card_ref)
    wanted = dict(set or {})
    drop = list(clear or [])
    blocked_by = wanted.pop("blocked_by", None)
    unknown = sorted({*wanted, *drop} - FLAG_KEYS)
    if unknown:
        raise reject(
            ILLEGAL_MOVE,
            f"flags {unknown} are not defined; legal keys are {sorted(FLAG_VALUE_KEYS)} "
            f"(`blocked_by` names a card and is stored as a link)",
            legal=sorted(FLAG_VALUE_KEYS),
        )
    if "risk" in wanted and wanted["risk"] not in RISK_LEVELS:
        raise reject(
            ILLEGAL_MOVE,
            f"risk must be one of {sorted(RISK_LEVELS)}",
            legal=sorted(RISK_LEVELS),
        )
    for name in ("needs_human", "suggest_split"):
        if name in wanted and not isinstance(wanted[name], bool):
            raise reject(ILLEGAL_MOVE, f"flag {name} is a boolean")
    mover_level = await agent_level(conn, project_id=card.project_id, actor_id=actor_id)
    if "needs_human" in drop and mover_level is not None:
        raise reject(
            ILLEGAL_MOVE,
            "clearing needs_human is a human move; an agent may not silence "
            "a signal escalation raised on its behalf",
            legal=sorted(FLAG_KEYS - {"needs_human"}),
        )
    flags = json.loads(card.flags)
    for name in drop:
        flags.pop(name, None)
    flags.update(wanted)
    await write_fields(
        conn,
        card.id,
        {"flags": json.dumps(flags, ensure_ascii=False, sort_keys=True)},
    )
    await publish(
        conn,
        module=MODULE,
        type="card.flagged",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"set": wanted, "clear": drop},
    )
    if blocked_by is not None:
        await link(
            conn,
            from_ref=card.id,
            to_ref=str(blocked_by),
            type="blocked_by",
            actor_id=actor_id,
        )
    return await find_card(conn, card.id)


async def link(conn, *, from_ref: str, to_ref: str, type: str, actor_id: str) -> LinkRow:
    """Blocked is a link, not a flag (docs/02)."""

    source = await find_card(conn, from_ref)
    target = await find_card(conn, to_ref)
    if type not in LINK_TYPES:
        raise reject(
            ILLEGAL_MOVE,
            f"link type must be one of {sorted(LINK_TYPES)}",
            legal=sorted(LINK_TYPES),
        )
    if source.id == target.id:
        raise reject(CONFLICT, "a card cannot link to itself")
    for existing in await links_of(conn, card_id=source.id, type=type):
        if existing.to_card == target.id:
            raise reject(CONFLICT, f"{source.key} already links to {target.key}")
    row = await insert_link(conn, from_card=source.id, to_card=target.id, type=type)
    await publish(
        conn,
        module=MODULE,
        type="card.linked",
        project_id=source.project_id,
        card_id=source.id,
        actor_id=actor_id,
        payload={"type": type, "to_card": target.id},
    )
    return row


async def unlink(conn, *, from_ref: str, to_ref: str, type: str, actor_id: str) -> None:
    source = await find_card(conn, from_ref)
    target = await find_card(conn, to_ref)
    await delete_link(conn, from_card=source.id, to_card=target.id, type=type)
    await publish(
        conn,
        module=MODULE,
        type="card.linked",
        project_id=source.project_id,
        card_id=source.id,
        actor_id=actor_id,
        payload={"type": type, "to_card": target.id},
    )


async def comment(conn, *, card_ref: str, actor_id: str, text: str) -> CardRow:
    """Comments are events (docs/03-notes); the cap is the card payload cap."""

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    require_tokens("card.comment", text, settings.limits.card_payload_tokens)
    await publish(
        conn,
        module=MODULE,
        type="comment.added",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"text": text},
    )
    return card


async def blocking_open(conn, card_id: str) -> list[str]:
    """Blocked cards: an open `blocked_by` link whose target is not `done`."""

    targets = [row.to_card for row in await links_of(conn, card_id=card_id, type="blocked_by")]
    return await open_ids(conn, targets)


def _debriefed(row: AttemptRow) -> bool:
    """An attempt row that carries a debrief of its own.

    `post_debrief` writes the verdict into the row it closes and `complete` writes
    `outcome`, so a row with neither is one the board closed on the agent's behalf:
    housekeeping's timeout debrief lives in the event feed (`attempt.debriefed`),
    not in the row. There is nothing in the row to inline; the prose still reached
    the feed, and `payload` invents nothing (KBN-4 owns that route's rows).
    """

    return bool(row.summary or row.outcome or row.failure_class)


async def debriefs(conn, *, card_ref: str, include_debriefs: int | None = None) -> list[AttemptRow]:
    """The debrief window docs/06 `get_card` names: newest first, clamped, never padded.

    The caller asks (`include_debriefs`), the project owns the width
    (`limits.debriefs_in_payload`), and the smaller window wins; `0` suppresses the
    section. Rows that carry no debrief are skipped before the window is cut, so the
    section shows the debriefs the card has rather than a run of blanks.
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    window = settings.limits.debriefs_in_payload
    wanted = window if include_debriefs is None else min(include_debriefs, window)
    if wanted <= 0:
        return []
    history = await for_card(conn, card_id=card.id)
    return [row for row in history if _debriefed(row)][:wanted]


async def blocker_keys(conn, *, card_id: str) -> list[str]:
    """Open blockers by key — the form docs/04 `BLOCKERS:` shows; ids stay internal."""

    return [(await find_card(conn, target)).key for target in await blocking_open(conn, card_id)]


async def payload(conn, *, card_ref: str, include_debriefs: int | None = None) -> str:
    """`get_card` (docs/06): the agent text payload, capped, never truncated.

    A read answers `BUDGET` like a write does, for the same reason: docs/04 rule 4
    forbids silent truncation, and a read that cut the tail would hand an agent a
    card it cannot argue with. The card stays readable — the refusal names the
    measured count and the cap, so the producer knows what to compress (an
    inlined-debriefs request is the widest thing the card can be asked for).
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    text = _payload_text(
        card.model_dump(mode="json"),
        key=card.key,
        blockers=await blocker_keys(conn, card_id=card.id),
        debriefs=await debriefs(conn, card_ref=card.id, include_debriefs=include_debriefs),
    )
    require_tokens("card.payload", text, settings.limits.card_payload_tokens)
    return text


async def raw(conn, *, card_ref: str) -> dict[str, Any]:
    """`get_card_raw` (docs/06): the whole card, JSON columns as JSON, plus the
    links docs/04 calls derived — the form tooling acts on programmatically.

    The text payload is the agent's cheap view; this is the exact view, so nothing
    here is capped: a card that will not fit the payload cap is still readable
    field by field, which is how a producer compresses it.
    """

    card = await find_card(conn, card_ref)
    fields = card.model_dump(mode="json")
    for column in sorted(JSON_COLUMNS & fields.keys()):
        fields[column] = json.loads(fields[column])
    return {
        **fields,
        "links": [row.model_dump(mode="json") for row in await links_of(conn, card_id=card.id)],
    }


async def raise_level(conn, *, card_ref: str, actor_id: str, failures: int) -> CardRow:
    """Escalation after budget exhaustion (docs/02-attempt-budget).

    Agents raise `min_level`; if the new level exceeds `levels.max_agent_level`
    the card is flagged `needs_human` and leaves agent queues.
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    to_level = card.min_level + 1
    await write_fields(conn, card.id, {"min_level": to_level})
    await publish(
        conn,
        module=MODULE,
        type="card.escalated",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"from_level": card.min_level, "to_level": to_level, "failures": failures},
    )
    if to_level > settings.levels.max_agent_level:
        card = await flag(conn, card_ref=card.id, actor_id=actor_id, set={"needs_human": True})
    return card


async def lower_level(conn, *, card_ref: str, actor_id: str, to_level: int) -> CardRow:
    """Humans may lower `min_level`, which resets the budget window (docs/02)."""

    card = await find_card(conn, card_ref)
    if to_level >= card.min_level:
        raise reject(ILLEGAL_MOVE, f"lowering needs a level below {card.min_level}")
    await write_fields(conn, card.id, {"min_level": to_level})
    await publish(
        conn,
        module=MODULE,
        type="card.escalated",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"from_level": card.min_level, "to_level": to_level, "failures": 0},
    )
    return await find_card(conn, card.id)


async def move(conn, *, card_ref: str, actor_id: str, to_stage: str, reason: str) -> CardRow:
    """One stage per card, moves through the docs/02 table only (docs/06)."""

    card = await find_card(conn, card_ref)
    if to_stage not in STAGES:
        raise reject(
            ILLEGAL_MOVE,
            f"stage must be one of {', '.join(STAGE_ORDER)}",
            legal=sorted(STAGES),
        )
    if to_stage == card.stage:
        raise reject(ILLEGAL_MOVE, f"card {card.key} is already in {card.stage}")
    if to_stage not in LEGAL_MOVES[card.stage]:
        raise reject(
            ILLEGAL_MOVE,
            f"{card.stage} -> {to_stage} is not a legal move for {card.key}",
            legal=sorted(LEGAL_MOVES[card.stage]),
        )
    settings = await resolve(conn, card.project_id)
    lease = await live_lease(conn, card_id=card.id)
    level = await agent_level(conn, project_id=card.project_id, actor_id=actor_id)
    agent = level is not None
    if agent and level < getattr(settings.stage, to_stage):
        raise reject(
            LEVEL_REQUIRED,
            f"entering {to_stage} needs level {getattr(settings.stage, to_stage)}; "
            f"the actor is at {level}",
            details={"required": getattr(settings.stage, to_stage), "actual": level},
        )
    if to_stage == "in_progress":
        # `ready -> in_progress` is the only road in, so the card is `ready` here:
        # the claim path owns this entry and a bare move_stage cannot cut in (docs/02).
        if lease is None or lease.actor_id != actor_id:
            raise reject(
                NOT_LEASE_HOLDER,
                f"entering in_progress needs the live lease held by the mover: "
                f"{card.key} has a lease held by {lease.actor_id if lease else 'no one'}",
            )
        blockers = await blocking_open(conn, card.id)
        if blockers:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} is blocked by {', '.join(blockers)}",
                details={"blocked_by": blockers},
            )
    elif card.stage == "in_progress":
        # Leaving in_progress belongs to whoever owns the work on the card: the live
        # lease if one is alive, otherwise the attempt row that was last recorded on
        # the card — a worker whose lease died is still the one finishing its move.
        # A live lease held by a different actor is the docs/06 stale-lease case.
        latest = await latest_attempt(conn, card_id=card.id)
        if lease is not None:
            owner = lease.actor_id
        elif latest is not None:
            owner = latest.actor_id
        else:
            owner = None
        if owner != actor_id:
            raise reject(
                STALE_LEASE if lease is not None else NOT_LEASE_HOLDER,
                f"only the lease holder may move {card.key} out of in_progress "
                f"(the card is owned by {owner or 'no'} actor)",
                details={"lease_actor_id": lease.actor_id if lease is not None else None},
            )
    if to_stage == "review_queue":
        closed = await latest_attempt(conn, card_id=card.id)
        if closed is None or closed.status != "completed" or closed.outcome != "success":
            raise reject(
                ILLEGAL_MOVE,
                f"entering review_queue requires complete_attempt(outcome=success) for {card.key}",
            )
        declared = [str(item["cmd"]) for item in json.loads(card.verification) if item.get("cmd")]
        reported = {
            str(item.get("cmd")): bool(item.get("ok"))
            for item in json.loads(closed.verification_results)
            if item.get("cmd")
        }
        not_ok = [cmd for cmd in declared if reported.get(cmd) is not True]
        if not_ok:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} declares verification commands; these did not pass as reported: "
                f"{not_ok}",
                details={"declared": declared, "not_ok": not_ok},
            )
    if to_stage == "in_review":
        closed = await latest_attempt(conn, card_id=card.id)
        if closed is not None and closed.actor_id == actor_id:
            raise reject(
                ILLEGAL_MOVE,
                f"a reviewer may not be the actor that produced the attempt ({closed.id})",
            )
        role = await role_of(conn, project_id=card.project_id, actor_id=actor_id)
        if not agent and role not in REVIEWER_ROLES:
            raise reject(
                ILLEGAL_MOVE,
                "a human reviewer must be a maintainer or an owner of the project",
            )
    if to_stage == "done":
        merged = [row for row in await branch_rows(conn, card_id=card.id) if row.status == "merged"]
        if card.branch is not None:
            merged = [row for row in merged if row.branch == card.branch]
        if not merged:
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} cannot be done: the ledger records no merged branch for it",
            )
    await write_fields(conn, card.id, {"stage": to_stage})
    await publish(
        conn,
        module=MODULE,
        type="card.moved",
        project_id=card.project_id,
        card_id=card.id,
        actor_id=actor_id,
        payload={"from_stage": card.stage, "to_stage": to_stage, "reason": reason},
    )
    return await find_card(conn, card.id)


async def pickable(
    conn,
    *,
    project_id: str,
    level: int | None = None,
    domains: list[str] | None = None,
) -> list[CardRow]:
    """Pickup filter (docs/05 step 1-3): `ready`, unblocked, not `needs_human`,
    level and domain eligible; sorted priority asc then created_at asc (FIFO
    within a priority band, to prevent starvation)."""

    rows = await list_cards(conn, project_id=project_id, stage="ready")
    chosen: list[CardRow] = []
    for row in rows:
        if await blocking_open(conn, row.id):
            continue
        if json.loads(row.flags).get("needs_human") is True:
            continue
        if level is not None and row.min_level > level:
            continue
        if domains and row.domain not in domains:
            continue
        chosen.append(row)
    return sorted(chosen, key=lambda row: (row.priority, row.created_at, row.number))


async def list_stage(
    conn,
    *,
    project_ref: str | None = None,
    stage: str | None = None,
    domain: str | None = None,
    limit: int | None = None,
) -> list[CardRow]:
    """docs/06 `list_cards` selection: the queue in queue order, blocked cards
    dropped from the live stages (`unblocked_only=true`, always), narrowed by
    domain and cut at `limit` — the queue's own order decides what a cut keeps.
    """

    project_id = None
    if project_ref is not None:
        project_id = (await find_project(conn, project_ref)).id
    rows = await list_cards(conn, project_id=project_id, stage=stage)
    if stage in ("ready", "in_progress", "review_queue", "in_review"):
        rows = [row for row in rows if not await blocking_open(conn, row.id)]
    if domain is not None:
        rows = [row for row in rows if row.domain == domain]
    return rows[:limit] if limit is not None else rows


async def list_rows(
    conn,
    *,
    project_ref: str | None = None,
    stage: str | None = None,
    domain: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """docs/06 `list_cards` rows: compact, and never a description.

    The queue is what an agent scans before it picks, so the columns it selects on
    are the whole answer — descriptions belong to `get_card`, one card at a time.
    """

    return [
        {
            "key": row.key,
            "title": row.title_en,
            "priority": row.priority,
            "stage": row.stage,
            "min_level": row.min_level,
        }
        for row in await list_stage(
            conn,
            project_ref=project_ref,
            stage=stage,
            domain=domain,
            limit=limit,
        )
    ]
