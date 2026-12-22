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

from ...core.dtime import now_text
from ...core.errors import (
    CONFLICT,
    ILLEGAL_MOVE,
    LEVEL_REQUIRED,
    MALFORMED_ARGUMENT,
    MALFORMED_COLUMN,
    NOT_LEASE_HOLDER,
    STALE_LEASE,
    UNKNOWN_CARD,
    UNKNOWN_FLAG,
    UNKNOWN_LABEL,
    Rejected,
    reject,
)
from ...core.limits import require_chars, require_tokens, require_words
from ...core.tokens import hash_token
from ...events.bus import publish
from ..actors.models import DEFAULT_LANG, ActorRow
from ..actors.repo import find_actor, find_human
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
from .columns import ScanColumns, parse_attempt_column, parse_column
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
    SPIKE_LABEL,
    STAGE_DEFAULT,
    STAGES,
    UNLINK_TYPES,
    CardRow,
    LinkRow,
)
from .repo import (
    comments_for_card,
    delete_link,
    distinct_labels,
    find,
    insert_card,
    insert_link,
    link_targets,
    linked_from,
    links_of,
    list_cards,
    open_ids,
    touch,
    who_linked,
    write_fields,
)

STAGE_ORDER = ("backlog", "refinement", "ready", "in_progress", "review_queue", "in_review", "done")

LEGAL_MOVES: Mapping[str, frozenset[str]] = {
    "backlog": frozenset({"refinement"}),
    # docs/02's diagram gives `done` exactly one incoming arrow, from
    # `in_review`, and there is no `refinement -> done` edge to grant: review is
    # mandatory for every card. The `spike` label exempts the **branch** half of
    # the `done` gate (see `move` below), never the review half — so a research
    # card walks `review_queue -> in_review -> done` like any other, because
    # research nobody read is the one output this board cannot reconstruct
    # afterwards.
    "refinement": frozenset({"ready"}),
    "ready": frozenset({"in_progress"}),
    "in_progress": frozenset({"ready", "refinement", "review_queue"}),
    "review_queue": frozenset({"in_review"}),
    "in_review": frozenset({"ready", "done"}),
    "done": frozenset(),
}

#: docs/06's `update_card` whitelist, read narrowly: the L1 row names
#: `context_pointers, labels` and the L2 row names the spec fields
#: `title_en, description_en, acceptance, verification, docs_notes, priority,
#: min_level (up only), branch` — nothing else. `domain` and `i18n` are **not**
#: among them, so they are not editable here: a card's domain is the router's
#: decision (docs/07) and its translations are the job queue's output (past M1),
#: and an agent that could rewrite either could move work out of the domain it
#: was picked for. `repo.py` keeps them in `WRITABLE` because those columns *are*
#: written — by the services that own those decisions, not by this whitelist.
UPDATABLE = frozenset(
    {
        "title_en",
        "description_en",
        "acceptance",
        "verification",
        "context_pointers",
        "docs_notes",
        "labels",
        "priority",
        "min_level",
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


#: The grammar docs/03 gives the four *list* columns, read at the one write path
#: that edits them. That file's DDL comments stay the authority — `labels TEXT
#: NOT NULL DEFAULT '[]' -- JSON array of strings`, `acceptance --
#: [{id,text,verify}]`, `verification -- [{cmd, note}]`, `context_pointers --
#: [{path,note}]` — and this table restates each shape as the words a refusal
#: names it with. The required keys are exactly the ones the payload render
#: indexes below (`_criterion`, `_command`, `_pointer`), which is why they are
#: required: a stored item missing one is a row whose next read has no answer
#: but a crash, on a card whose write answered success. The optional tail
#: (`verify`, `note`) stays optional, exactly as `card add` leaves it, and the
#: columns stay JSON-as-text — real JSON columns are the Postgres migration's
#: decision (docs/09 Stack), not this guard's.
LIST_COLUMNS: Mapping[str, Mapping[str, Any]] = {
    "labels": {"expected": "a JSON array of strings", "item": str, "keys": ()},
    "acceptance": {
        "expected": 'a JSON array of objects, each with "id" and "text" '
        '(and an optional "verify")',
        "item": dict,
        "keys": ("id", "text"),
    },
    "verification": {
        "expected": 'a JSON array of objects, each with "cmd" (and an optional "note")',
        "item": dict,
        "keys": ("cmd",),
    },
    "context_pointers": {
        "expected": 'a JSON array of objects, each with "path" (and an optional "note")',
        "item": dict,
        "keys": ("path",),
    },
}

#: The stages a split is allowed from and the two words `keep` takes (docs/06's
#: `split_card` row, KBN-75). The M1 row stated the effect and named neither;
#: these are the rules the card's description answers — the parent leaves
#: `in_progress`/`refinement` — named here once, the way `reviews.service` names
#: its verdicts, because a stage the marking would silently skip, or a third
#: keep word, would be a mode nobody chose.
SPLIT_STAGES: frozenset[str] = frozenset({"refinement", "in_progress"})
KEEP_NONE = "none"
KEEP_SUMMARY = "summary"
KEEP_MODES: frozenset[str] = frozenset({KEEP_NONE, KEEP_SUMMARY})

#: The child object docs/06's row types (KBN-75 filled the hole the M1 row
#: left: `children: [...]` untyped). The six required keys are what a
#: one-session-sized child is made of — docs/04's field reference, and the
#: `review_queue` gate's reading of the child's own acceptance items and
#: verification commands (02-rules) — and the two optional ones are
#: refinement's other outputs: 02 names `docs_notes`, and 04 calls
#: `context_pointers` the context-economy lever. `labels` and `min_level` are
#: deliberately not carried: KBN-74's recorded reading gives the child clean
#: labels, and the default level is the L1 size docs/10's M2 walk names.
CHILD_REQUIRED: tuple[str, ...] = (
    "title_en",
    "description_en",
    "acceptance",
    "verification",
    "priority",
    "domain",
)
CHILD_OPTIONAL: tuple[str, ...] = ("docs_notes", "context_pointers")
#: The outer kind each key of a child object holds — the ask the SDK's
#: `list[dict]` cannot type, read here before `create` is handed it (the
#: `post_debrief` pointers precedent: the outer kind only, `MALFORMED_ARGUMENT`
#: naming the key and the found kind). The full grammar of the values is
#: `create`'s: the caps and `require_list_shape` exactly as any create answers.
CHILD_KINDS: Mapping[str, type] = {
    "title_en": str,
    "description_en": str,
    "priority": int,
    "domain": str,
    "acceptance": list,
    "verification": list,
    "docs_notes": str,
    "context_pointers": list,
}
#: The words the kind refusal above names, one per kind.
CHILD_KIND_WORDS: Mapping[type, str] = {str: "a string", int: "an integer", list: "a list"}

#: The text `keep=summary` writes onto the parent: a pointer set first (docs/04
#: "Pointers over prose") naming the siblings by key, then the one sentence
#: that says what the card itself is now. A module constant, not a `guidance.*`
#: setting: this card adds no setting key, and docs/09's guidance table names
#: none for this text — if the board later wants it operator-tunable, that
#: table is where the key belongs (the `guidance.timeout_debrief` pattern).
SPLIT_SUMMARY = "Split into siblings: {keys}. This card is kept as the record of what it became."


def _shape_refusal(column: str, value: Any, why: str) -> Rejected:
    """The docs/06 `MALFORMED_ARGUMENT` service case for a badly shaped list column.

    Its `details` carry the three facts the caller can act on — which field it
    sent, the shape docs/03 gives that column, and the value it sent — and it
    carries no `legal`, because the field is named right and only its value is
    wrong (06-conventions). The message names the column and not the call: a
    create and an update refused by this one function have to answer with the
    same body, whichever path carried the same badly shaped list (docs/06,
    KBN-48).
    """

    return reject(
        MALFORMED_ARGUMENT,
        f"the {column} of a card is carried as JSON text, and this one {why}",
        details={
            "field": column,
            "expected": LIST_COLUMNS[column]["expected"],
            "received": value,
        },
    )


def _empty_value_refusal(column: str, value: Any, index: int, key: str) -> Rejected:
    """The docs/06 `MALFORMED_ARGUMENT` service case for an empty required value.

    Since KBN-51: a required key's value that is the empty string is refused
    here, naming the column, the item's position and the key, so the caller
    knows which flag to retype. The `details` carry `index` and `key` beside
    the usual `field`, `expected` and `received`.
    """

    return reject(
        MALFORMED_ARGUMENT,
        f"the {column} of a card is carried as JSON text, and this one holds "
        f"an item at position {index} whose '{key}' is an empty string",
        details={
            "field": column,
            "expected": LIST_COLUMNS[column]["expected"],
            "received": value,
            "index": index,
            "key": key,
        },
    )


def require_list_shape(column: str, value: Any) -> None:
    """One list column's docs/03 grammar, read before anything of the write lands.

    docs/06 (06-conventions, KBN-46): a real list where text belongs, text that
    is not JSON, and JSON that parses into another shape are refused alike. The
    two answers this guard replaces each store a row the board cannot read back —
    a driver handed a value it cannot bind, or a column holding text the next
    read cannot parse — and this module's own render indexes these very keys
    while measuring `limits.card_payload_tokens`, so a stored item missing one
    crashes the reading of a card whose writing answered success.

    Both write paths call it (KBN-48): `update` is handed the column as text and
    checks what it was given, `create` renders its Python values into exactly the
    text the column would hold and checks that. One function, so the same badly
    shaped list answers the same way from either path — and `details.received`
    is the stored text in both cases, which is what makes the two answers the
    same body rather than two wordings.

    Since KBN-51, a required value that is the empty string is also refused
    here: the keys a read needs to name an item must hold a non-empty string,
    because an empty one makes the item impossible to name in the
    `review_queue` gate's reported map.
    """

    shape = LIST_COLUMNS[column]
    if not isinstance(value, str):
        raise _shape_refusal(column, value, f"is a real {type(value).__name__}, not JSON text")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise _shape_refusal(column, value, "is not JSON text at all") from exc
    if not isinstance(parsed, list):
        raise _shape_refusal(column, value, "parses to something other than an array")
    for i, item in enumerate(parsed):
        if not isinstance(item, shape["item"]):
            kind = "a string" if shape["item"] is str else "an object"
            raise _shape_refusal(column, value, f"holds an item that is not {kind}")
        missing = [named for named in shape["keys"] if named not in item]
        if missing:
            raise _shape_refusal(
                column, value, f"holds an item missing {', '.join(missing)}"
            )
        for key in shape["keys"]:
            val = item.get(key)
            if isinstance(val, str) and val == "":
                raise _empty_value_refusal(column, value, i, key)


# `parse_column` lives in `.columns` now (KBN-50): the repo's own label scan has
# to reach the same parse, and `repo.py` may not import the service that imports
# it. It is imported above, so a caller that reached it through `cards.service` —
# the compact `card show` projection in `cli.py` — still reaches the one parse.


def _list_column(column: str, text: Any, *, card_key: str) -> list:
    """A JSON-list column read as its items (the columns hold JSON as text).

    The same docs/03 shape `require_list_shape` demands of a write is what this
    read accepts: an object stored where an array belongs, an item of the wrong
    kind, and an item missing a key the render indexes are all the same
    unreadable state, and each of them answers `MALFORMED_COLUMN` naming the card
    and the column instead of a `KeyError` out of the renderer (docs/06
    06-conventions, KBN-46).
    """

    shape = LIST_COLUMNS[column]
    parsed = parse_column(column, text, card_key=card_key)
    unreadable = reject(
        MALFORMED_COLUMN,
        f"the {column} column of this card does not hold the shape docs/03 declares "
        "for it",
        details={"card": card_key, "column": column},
    )
    if not isinstance(parsed, list):
        raise unreadable
    for item in parsed:
        if not isinstance(item, shape["item"]) or any(
            named not in item for named in shape["keys"]
        ):
            raise unreadable
    return parsed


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
    never a re-derived guess, and a row renders what it has: a successful close
    carries an `outcome` and no summary, so it comes out as the verdict alone. A
    swept lease is not a row whose verdict lives elsewhere — since KBN-67 the
    sweep writes its `timeout` class and its `guidance.timeout_debrief` summary
    onto the row it closes, so this renders `[timeout] <that text>` off its own
    columns and the `attempt.debriefed` feed row restates the same fact.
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
    pointers = _list_column("context_pointers", row["context_pointers"], card_key=key)
    if pointers:
        lines.append("CONTEXT: " + ", ".join(_pointer(pointer) for pointer in pointers))
    acceptance = _list_column("acceptance", row["acceptance"], card_key=key)
    if acceptance:
        lines.append("ACCEPTANCE: " + " | ".join(_criterion(item) for item in acceptance))
    verification = _list_column("verification", row["verification"], card_key=key)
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
        # docs/06-conventions: a refusal's `details` carry what the caller can
        # act on, and an unknown key's actionable fact is exactly the key it
        # named wrong. KBN-41 made this explicit at the door: `get_branch` must
        # answer `UNKNOWN_CARD` naming the key, never an empty ledger an
        # unverified name could be mistaken for.
        raise reject(UNKNOWN_CARD, f"no card {ref}", details={"card": ref})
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
    # The four list columns arrive here as Python values and are rendered above
    # into exactly the JSON text the column holds, so the guard docs/06 puts on
    # an edit is read here on that same text: `create` and `update` call one
    # function, and a create ask carrying the same badly shaped list as an edit
    # ask is refused with the same body (docs/06 `MALFORMED_ARGUMENT`, service
    # case, KBN-46 and KBN-48). It runs before the mint below and before the cap
    # render, so a refused create consumes nothing at all — no row, no
    # `card.created` event and no card number: the number this ask did not earn
    # is still there for the next one.
    for column in sorted(LIST_COLUMNS):
        require_list_shape(column, fields[column])
    number = await next_card_number(conn, project_id=project.id)
    key = f"{project.prefix}-{number}"
    # The number is minted before the cap check, so a refused create sits in the
    # same transaction as the bump and rolls back with it — the card sequence does
    # not skip a number the card that would have used it never got (docs/09: one
    # transaction per mutation). The cap can only be measured on a rendered
    # payload, and that payload contains the key the mint produced; the shape
    # guard above consumes nothing, so it runs before this line. `branch` stays
    # None: refinement sets it (docs/07).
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


async def create_subtask(
    conn,
    *,
    parent_ref: str,
    actor_id: str,
    title: str,
    description: str = "",
    acceptance: list[dict] | None = None,
    priority: int | None = None,
    domain: str | None = None,
) -> CardRow:
    """docs/06's `create_subtask`: the child card, minted in the parent's project.

    The child is a `create` away — the one writer of a card row — so the caps
    and the pre-mint list guard apply exactly as they apply to any create: a
    child too wide to read answers `BUDGET` naming the subject and consumes no
    card number (KBN-48), and a badly shaped `acceptance` answers the same
    `MALFORMED_ARGUMENT` the `update_card` row reads. The `parent` link from
    the child to the parent, the `card.created` and `card.linked` rows and the
    `updated_at` bumps all land in the caller's one transaction (docs/09: one
    transaction per mutation), so a refused child writes nothing at all.

    The level gate is the board's own, as docs/06 declares the row: an agent
    below `stage.refinement` is refused `LEVEL_REQUIRED` here, in the service
    both doors share — minting a child is refinement work, the stage docs/02
    names for decomposing — and a human carries no level (docs/05) while the
    row names no role, so none is asked.

    The stage inheritance is the row's stated case plus the rule KBN-74
    recorded where the row stated one example and no more: from a `refinement`
    parent the child is `ready`; from a parent in any other stage it is
    `refinement`. Mirroring the parent is not available past `refinement` —
    `in_progress` needs a live lease, `review_queue` a closed success attempt,
    `in_review` and `done` the review and ledger gates a just-minted row
    cannot pass — and `refinement` is where a child born of a parent the board
    has not shaped or has already moved past gets its own shaping pass.

    The two readings the card asked to have recorded rather than assumed: the
    `parent` link is **not** a blocking source — `blocking_open` and
    `pickable` read `blocked_by` rows alone (docs/02-rules), so the child is
    pickable and claimable like any card — and the child starts with **clean
    `labels`**: `create` mints `[]`, and inheriting the parent's would hand
    the child rules nobody asked for it (`risky`'s human review, `spike`'s
    branch exemption).
    """

    parent = await find_card(conn, parent_ref)
    settings = await resolve(conn, parent.project_id)
    level = await agent_level(conn, project_id=parent.project_id, actor_id=actor_id)
    if level is not None and level < settings.stage.refinement:
        raise reject(
            LEVEL_REQUIRED,
            f"creating a subtask of {parent.key} needs level {settings.stage.refinement}; "
            f"the actor is at {level}",
            details={"required": settings.stage.refinement, "actual": level},
        )
    stage = "ready" if parent.stage == "refinement" else "refinement"
    child = await create(
        conn,
        project_ref=parent.project_id,
        actor_id=actor_id,
        title=title,
        description=description,
        acceptance=acceptance,
        priority=priority,
        domain=domain,
        stage=stage,
    )
    await link(
        conn,
        from_ref=child.id,
        to_ref=parent.id,
        type="parent",
        actor_id=actor_id,
    )
    return await find_card(conn, child.id)


async def split(
    conn,
    *,
    card_ref: str,
    actor_id: str,
    children: list[dict],
    keep: str,
) -> dict[str, Any]:
    """docs/06's `split_card`: one coarse card becomes its siblings, one transaction.

    The refinement tool par excellence. Every child is a `create` away — the one
    writer of a card row — so the caps and the pre-mint list guard apply to each
    child exactly as they apply to any create (KBN-48), each child carries a
    `split_from` link naming the parent, and the parent's marking per `keep`
    lands in the caller's one transaction beside them: a refused child writes
    nothing, costs the parent nothing and consumes no card number, because the
    transaction is one transaction. The alternative the card recorded and did
    not build — creating the children that fit and refusing the rest — would
    leave a parent split in half by a cap nobody chose.

    The readings this function carries, each the narrow one the card asked to
    have recorded rather than assumed:

    * **Stage and actor** (docs/06's row stated the effect and named neither):
      a split is allowed from `refinement` — the stage 02 names for decomposing
      — and from `in_progress`, where a worker discovers the card is too coarse;
      any other stage answers `ILLEGAL_MOVE` naming the legal pair. The level
      gate is the board's own, as the row declares it: an agent below
      `stage.refinement` is refused `LEVEL_REQUIRED` here — splitting is
      refinement work, as `create_subtask`'s gate is — and a human carries no
      level (docs/05) while the row names no role, so none is asked. From
      `in_progress` the 02 ownership guard bites as it does for every move out
      of that stage: the live lease holder, or the last attempt's actor when no
      lease is live (`STALE_LEASE` / `NOT_LEASE_HOLDER`) — the split deals with
      the card's work, and who may decompose a card under lease belongs to
      whoever holds it, whichever `keep` mode follows.
    * **The marking is the split's own act, not a `move_stage` edge.** `done`
      is not in `in_progress`'s legal set (02's machine), so `keep=none` cannot
      ride `move` — and the `done` ledger gate does not judge it either: the
      gate reads a claim of completion (02-rules), and the split claims a
      decomposition, the work living on in the siblings, each of which its own
      `done` gate will judge. docs/02's diagram draws the `parent → done` note
      as the split's own arrow for exactly this reason.
    * **The parent's own attempt and ledger rows are untouched.** 07: a ledger
      row is not rewritten after the fact — every existing row stays as the
      record of what was believed, and the split neither fabricates a `merged`
      report nor closes the attempt the parent's actor holds. The `partial`
      outcome that 03 says is "normally followed by `split_card`" is the
      producer's own close, filed before or after by the same rules; this
      function writes no attempt row and no ledger row.
    * **`keep=summary` keeps the stage it was in** ("keeps" read literally) and
      makes the card a summary card by its text: `description_en` is rewritten
      to a pointer set naming the siblings by key (04 "Pointers over prose"),
      `canonical_hash` recomputed the way `update` recomputes it, the rewrite
      measured as any description write is (09-config), and the `split_from`
      rows are the link record of what it became. `keep=none` writes no text —
      the closed card's words stay as the record of what it was.
    * **Child stages** follow the `create_subtask` inheritance this module
      records: a `refinement` parent shapes a `ready` child — the case
      docs/10's M2 walk needs, an L1 agent completing one sibling — and an
      `in_progress` parent a `refinement` one, where its own shaping pass
      happens. No branch is minted: docs/10 lists branch-creation policy
      beside `split_card`, not inside it, and `link_branch` (M1) is how a
      sibling gets its branch.
    """

    # The ask is read before the board (the `record_review` precedent, KBN-73):
    # every refusal below writes nothing, and the caller files again.
    if keep not in KEEP_MODES:
        raise reject(
            ILLEGAL_MOVE,
            f"keep must be one of {sorted(KEEP_MODES)}: the marking branches on the "
            "two words, and a third would be a mode nobody chose",
            legal=sorted(KEEP_MODES),
        )
    if not isinstance(children, list):
        raise reject(
            MALFORMED_ARGUMENT,
            "children is carried as a list of child objects, one per sibling",
            details={
                "field": "children",
                "expected": "a JSON array of child objects",
                "found": type(children).__name__,
            },
        )
    if not children:
        raise reject(
            MALFORMED_ARGUMENT,
            "a split creates the siblings it names, and an empty list names none",
            details={
                "field": "children",
                "expected": "one or more child objects",
                "received": children,
            },
        )
    for index, child in enumerate(children):
        if not isinstance(child, dict):
            raise reject(
                MALFORMED_ARGUMENT,
                f"child {index} is an object the child shape types, not {type(child).__name__}",
                details={"child": index, "expected": "an object", "found": type(child).__name__},
            )
        missing = [key for key in CHILD_REQUIRED if key not in child]
        if missing:
            raise reject(
                MALFORMED_ARGUMENT,
                f"child {index} is missing {', '.join(missing)}; the shape docs/06's row "
                "types carries every sibling's acceptance items and verification commands",
                details={
                    "child": index,
                    "missing": missing,
                    "expected": sorted(CHILD_REQUIRED + CHILD_OPTIONAL),
                },
            )
        unknown = sorted(set(child) - set(CHILD_KINDS))
        if unknown:
            raise reject(
                MALFORMED_ARGUMENT,
                f"child {index} carries {', '.join(unknown)}, which the child shape does not type",
                legal=sorted(CHILD_KINDS),
                details={"child": index, "unknown": unknown},
            )
        for key in sorted(set(child) & set(CHILD_KINDS)):
            value = child[key]
            # `bool` is an `int` in Python, and a priority of `true` is a value
            # the docs/04 range check would read as 1 — the outer kind guard
            # refuses it here, by name, before `create` ever sees it.
            wrong_kind = not isinstance(value, CHILD_KINDS[key]) or (
                CHILD_KINDS[key] is int and isinstance(value, bool)
            )
            if wrong_kind:
                raise reject(
                    MALFORMED_ARGUMENT,
                    f"child {index}'s {key} holds {type(value).__name__}, not "
                    f"{CHILD_KIND_WORDS[CHILD_KINDS[key]]}",
                    details={
                        "child": index,
                        "key": key,
                        "expected": CHILD_KIND_WORDS[CHILD_KINDS[key]],
                        "found": type(value).__name__,
                    },
                )

    parent = await find_card(conn, card_ref)
    settings = await resolve(conn, parent.project_id)

    level = await agent_level(conn, project_id=parent.project_id, actor_id=actor_id)
    if level is not None and level < settings.stage.refinement:
        raise reject(
            LEVEL_REQUIRED,
            f"splitting {parent.key} needs level {settings.stage.refinement}; "
            f"the actor is at {level}",
            details={"required": settings.stage.refinement, "actual": level},
        )

    if parent.stage not in SPLIT_STAGES:
        raise reject(
            ILLEGAL_MOVE,
            f"{parent.key} can only be split from {sorted(SPLIT_STAGES)}; it is in "
            f"{parent.stage}",
            legal=sorted(SPLIT_STAGES),
        )

    if parent.stage == "in_progress":
        # The 02 ownership guard, read exactly as `move` reads it when leaving
        # `in_progress`: the live lease if one is alive, otherwise the attempt
        # row last recorded on the card.
        lease = await live_lease(conn, card_id=parent.id)
        latest = await latest_attempt(conn, card_id=parent.id)
        if lease is not None:
            owner = lease.actor_id
        elif latest is not None:
            owner = latest.actor_id
        else:
            owner = None
        if owner != actor_id:
            raise reject(
                STALE_LEASE if lease is not None else NOT_LEASE_HOLDER,
                f"only the lease holder may split {parent.key} out of in_progress "
                f"(the card is owned by {owner or 'no'} actor)",
                details={"lease_actor_id": lease.actor_id if lease is not None else None},
            )

    # The writes, all in the caller's one transaction: every child minted and
    # linked, then the parent marked. A refusal anywhere above this line, or a
    # cap refusal inside `create`, rolls all of it back — the card sequence
    # bumps and rolls back with the transaction (docs/09), so a refused split
    # consumes no number.
    child_stage = "ready" if parent.stage == "refinement" else "refinement"
    rows = []
    for child in children:
        row = await create(
            conn,
            project_ref=parent.project_id,
            actor_id=actor_id,
            title=child["title_en"],
            description=child["description_en"],
            acceptance=child["acceptance"],
            verification=child["verification"],
            context_pointers=child.get("context_pointers"),
            docs_notes=child.get("docs_notes"),
            priority=child["priority"],
            domain=child["domain"],
            stage=child_stage,
        )
        await link(
            conn,
            from_ref=row.id,
            to_ref=parent.id,
            type="split_from",
            actor_id=actor_id,
        )
        rows.append(row)
    keys = ", ".join(row.key for row in rows)

    if keep == KEEP_NONE:
        # The split's own act, not a `move` (the docstring's reading): the stage
        # is written directly and the `card.moved` row says what happened and
        # why, in the same transaction.
        await write_fields(conn, parent.id, {"stage": "done"})
        await publish(
            conn,
            module=MODULE,
            type="card.moved",
            project_id=parent.project_id,
            card_id=parent.id,
            actor_id=actor_id,
            payload={
                "from_stage": parent.stage,
                "to_stage": "done",
                "reason": f"split into siblings: {keys}",
            },
        )
        marked = "done"
    else:
        summary = SPLIT_SUMMARY.format(keys=keys)
        require_words("card.description", summary, settings.limits.description_words)
        merged = {
            **parent.model_dump(mode="json"),
            "description_en": summary,
            "canonical_hash": hash_token(parent.title_en + summary),
        }
        require_tokens(
            "card.payload",
            _payload_text(
                merged,
                key=parent.key,
                blockers=await blocker_keys(conn, card_id=parent.id),
                debriefs=await debriefs(conn, card_ref=parent.id),
            ),
            settings.limits.card_payload_tokens,
        )
        await write_fields(
            conn,
            parent.id,
            {"description_en": summary, "canonical_hash": merged["canonical_hash"]},
        )
        await publish(
            conn,
            module=MODULE,
            type="card.updated",
            project_id=parent.project_id,
            card_id=parent.id,
            actor_id=actor_id,
            payload={"fields": ["canonical_hash", "description_en"]},
        )
        marked = parent.stage

    return {
        "key": parent.key,
        "stage": marked,
        "children": [{"key": row.key, "stage": row.stage} for row in rows],
    }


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
    A call naming no field is refused `MALFORMED_ARGUMENT` with the editable set
    in `legal`, so neither door can answer success for an edit that changed
    nothing (docs/06 `MALFORMED_ARGUMENT`, service case). A value for one of the
    four list columns is refused by the same code when it is not the shape that
    column holds as JSON text — the shape docs/03 declares and the table below
    restates — and it is refused here, at the one call both doors share, before
    any column is written.
    """

    card = await find_card(conn, card_ref)
    # An edit that names no field edited nothing, and the only other answer was
    # success: a `card.updated` row listing no fields plus the `updated_at` bump
    # `write_fields` always writes. The feed is the record of what changed, so
    # that pair would be an audit row claiming a change that did not happen
    # (docs/06 `MALFORMED_ARGUMENT`, service case). `legal` is the editable set,
    # which is what the caller can act on; nothing below this line runs, so the
    # transaction commits no column, no event and no bump.
    if not fields:
        raise reject(
            MALFORMED_ARGUMENT,
            "the update named no field, so there is nothing to edit",
            legal=sorted(UPDATABLE),
        )
    unknown = sorted(set(fields) - set(UPDATABLE))
    if unknown:
        raise reject(
            ILLEGAL_MOVE,
            f"fields {unknown} are not editable here; stage moves through move_stage, "
            "flags through flag, the assignee mirror through claim",
            legal=sorted(UPDATABLE),
        )
    # The four list columns are carried as JSON *text* by both doors (docs/06
    # `update_card`, KBN-45), and docs/03 types what that text must parse to. The
    # shape is read here rather than at a door because this is the one function
    # every edit in that row goes through, so one guard covers both doors — and
    # it is read *before* anything below runs: a real list would reach the driver
    # as a value it cannot bind, and text that parses into another shape would
    # store a row this module's own render cannot read back (it indexes `id` and
    # `text`, `cmd` and `path` while measuring `limits.card_payload_tokens`). A
    # refused value stores nothing at all: no column, no `card.updated` event and
    # no `updated_at` bump (docs/06 `MALFORMED_ARGUMENT`, service case).
    for column in sorted(LIST_COLUMNS.keys() & fields.keys()):
        require_list_shape(column, fields[column])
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
    # The enqueue trigger (docs/04-i18n): the canonical text changed — whether
    # that enqueues (mode, stage, languages) is the jobs module's rule and it
    # writes its own table; this module reports the fact and decides nothing.
    # The import is function-level because jobs.service imports this module for
    # the result write (`store_translation`) — a top-level import here would be
    # a cycle the microservice path (docs/09) would have to untangle later.
    if "canonical_hash" in fields and fields["canonical_hash"] != card.canonical_hash:
        from ..jobs.service import maybe_enqueue

        await maybe_enqueue(
            conn, card=card, canonical_hash=fields["canonical_hash"], actor_id=actor_id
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

    The ask rewrites the `flags` column, so it reads that column first, and it reads
    it through `parse_column`: text that does not parse into the JSON docs/03
    declares for it is refused `MALFORMED_COLUMN` naming the card and the column
    (docs/06 06-conventions, KBN-49). The guard sits here rather than at a door
    because a consult is not a transport detail — the refusal is what the whole ask
    answers, and it writes nothing: no `flags` column, no `card.flagged` row and no
    `updated_at` bump. Reading the damage as *no flags set* would let the ask
    overwrite a value the board could not read, which docs/06 refuses everywhere.

    An ask that names no key at all is refused `MALFORMED_ARGUMENT` before any of
    the guards below run (docs/06 06-conventions, KBN-71): it asked for a flag
    change and named nothing to change, the flag side of the empty edit the
    `update_card` case refuses, and answering it with success would write the
    column's text back as it stands beside a `card.flagged` row listing no flags
    and the `updated_at` bump `write_fields` always writes — an audit row claiming
    a change that did not happen. Like the parse guard it sits here rather than at
    a door, so neither transport holds a check of its own and both doors answer one
    body; `blocked_by` is a key the ask can name, so the guard reads the ask before
    the pop below and an ask carrying `blocked_by` alone stays a link write.
    """

    card = await find_card(conn, card_ref)
    wanted = dict(set or {})
    drop = list(clear or [])
    # An ask that names no key named nothing to change, and the only other answer
    # was success: the column's text written back as it stands, a `card.flagged`
    # row listing no flags, and the `updated_at` bump `write_fields` always writes
    # — an audit row claiming a change that did not happen (docs/06
    # `MALFORMED_ARGUMENT`, service case, the flag side of the empty edit KBN-45
    # refused). The guard reads the ask before the `blocked_by` pop below, because
    # that key is a key the ask can name: an ask carrying it alone is a link
    # write, not an empty ask. `details` carry the ask as received, normalized to
    # what this call reads, so an omitted argument and an empty one answer one
    # body at the two doors; `legal` carries the keys the caller can choose from.
    # Nothing below this line runs, so the transaction commits no column, no
    # event and no bump.
    if not wanted and not drop:
        raise reject(
            MALFORMED_ARGUMENT,
            f"the flag ask named no key, so there is nothing to flag; legal keys are "
            f"{sorted(FLAG_VALUE_KEYS)} (`blocked_by` names a card and is stored as a link)",
            legal=sorted(FLAG_VALUE_KEYS),
            details={"set": wanted, "clear": drop},
        )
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
    flags = parse_column("flags", card.flags, card_key=card.key)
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


async def _closed_cycle(conn, *, blocked_from: str, blocked_to: str) -> list[str]:
    """A `blocked_by` path that already runs from `blocked_from` to `blocked_to`.

    Adding a `blocked_by` link back the other way (`blocked_to -> blocked_from`) would put
    every card on that path in a cycle: each is blocked by a card that is blocked by it, so
    none of them can ever become pickable and none can reach `done`. docs/06-conventions
    makes that a refusal written before the link lands, "not patched later", and names
    the code — `CONFLICT`, the same as the self-link, the duplicate and the cross-project
    pair.
    Breadth-first, so the refusal names the shortest cycle rather than any walk.
    """

    paths: list[list[str]] = [[blocked_from]]
    seen: set[str] = {blocked_from}
    index = 0
    while index < len(paths):
        path = paths[index]
        index += 1
        for row in await links_of(conn, card_id=path[-1], type="blocked_by"):
            if row.to_card == blocked_to:
                return [*path, blocked_to]
            if row.to_card not in seen:
                seen.add(row.to_card)
                paths.append([*path, row.to_card])
    return []


async def write_primary_branch(
    conn,
    *,
    card_ref: str,
    branch: str,
) -> None:
    """docs/03's `branch` column: the card's **primary** branch, first link wins.

    The pointer is the cards module's own column, so this is the half that owns the write
    — the git ledger asks for it and never reaches into `cards.repo` (docs/09's one write
    path: cross-module reads are fine, cross-module writes are not). docs/07 makes the
    first link the primary one, so a card that already carries a pointer keeps it: a
    second, stacked link is a ledger fact, not a re-pointing of the card.

    The first link writes the `BRANCH:` line `_payload_lines` renders (docs/04), so it
    changes the card exactly as an edit does and the write-side payload cap measures it
    the same way (docs/09 limits + enforcement, KBN-62): the card as it would read
    afterwards, against `limits.card_payload_tokens`. A first link that would cross the
    cap answers the same `BUDGET` body an over-cap edit answers, naming `measured` and
    `cap`, and is refused **before** `write_fields`: nothing is truncated and no branch
    name is clamped, and the caller's route back is a shrinking `card update`, which
    always lands. A card that already carries a pointer returns above this render — a
    stacked link changes no line, so measuring it could only refuse a write that lands
    no payload line; that first-link-wins guard staying ahead of the cap is also what
    keeps a refused pointer from ever being the difference between a card that closes
    and one that does not. The ledger row this write follows was inserted in the
    caller's one transaction (gitops.service.link), so a refusal here rolls it back
    too: the ledger row and the pointer are one transaction, or neither (docs/06
    `link_branch`).
    """

    card = await find_card(conn, card_ref)
    if card.branch is not None:
        return
    settings = await resolve(conn, card.project_id)
    require_tokens(
        "card.payload",
        _payload_text(
            {**card.model_dump(mode="json"), "branch": branch},
            key=card.key,
            blockers=await blocker_keys(conn, card_id=card.id),
            debriefs=await debriefs(conn, card_ref=card.id),
        ),
        settings.limits.card_payload_tokens,
    )
    await write_fields(conn, card.id, {"branch": branch})


async def store_translation(
    conn,
    *,
    card_ref: str,
    lang: str,
    title: str,
    description: str,
    src_hash: str,
) -> None:
    """The `i18n` column's write path (docs/03, docs/04-i18n): one language's
    translation entry, merged into the column and bumped with the card.

    The jobs module asks for this write and never reaches into `cards.repo`
    (docs/09's one write path, the `write_primary_branch` precedent read
    across): `i18n` is the cards module's column, its translations are the job
    queue's output, and the whitelist above keeps them out of `update_card`
    precisely because the queue — not an agent editing the card — decides what
    lands. The caps are the card's own (`limits.title_chars`,
    `limits.description_words`): a translation is the card's text in another
    language, and over-cap text is `BUDGET` here too — measured and refused,
    never truncated; the refusal rolls the caller's transaction back with it,
    so the job stays leased and nothing lands half-way.

    The feed copy of the translation landing is the jobs module's `job.done`
    (emitted by the caller in the same transaction); this write carries no
    event of its own, the way `write_primary_branch` carries none — the row and
    the bump are the fact, the caller's event is its copy. The column's shape
    is read through `parse_column` first: damaged `i18n` text is
    `MALFORMED_COLUMN` (docs/06 06-conventions), never a merge over a value
    the board could not read.
    """

    card = await find_card(conn, card_ref)
    settings = await resolve(conn, card.project_id)
    require_chars("card.title", title, settings.limits.title_chars)
    require_words("card.description", description, settings.limits.description_words)
    i18n = parse_column("i18n", card.i18n, card_key=card.key)
    i18n[lang] = {
        "title": title,
        "description": description,
        "src_hash": src_hash,
        "translated_at": now_text(),
    }
    await write_fields(conn, card.id, {"i18n": json.dumps(i18n, ensure_ascii=False)})


async def link(conn, *, from_ref: str, to_ref: str, type: str, actor_id: str) -> LinkRow:
    """Blocked is a link, not a flag (docs/02), and the graph rules are docs/06-conventions's.

    Four refusals answer `CONFLICT` before the row is written — a self-link, a duplicate
    of a link already recorded, a pair from two projects (cross-project blocking is docs/10
    candidate territory, not a link this project can carry), and a `blocked_by` link that
    would close a cycle. One code for all four because docs/06 says why: a graph that lets
    those in has no legal move left on the cards inside it.
    """

    source = await find_card(conn, from_ref)
    target = await find_card(conn, to_ref)
    if type not in LINK_TYPES:
        raise reject(
            ILLEGAL_MOVE,
            f"link type must be one of {sorted(LINK_TYPES)}",
            legal=sorted(LINK_TYPES),
        )
    if source.id == target.id:
        raise reject(CONFLICT, f"{source.key} cannot link to itself")
    if source.project_id != target.project_id:
        raise reject(
            CONFLICT,
            f"{source.key} and {target.key} belong to different projects",
            details={"from_project": source.project_id, "to_project": target.project_id},
        )
    for existing in await links_of(conn, card_id=source.id, type=type):
        if existing.to_card == target.id:
            raise reject(CONFLICT, f"{source.key} already links to {target.key}")
    if type == "blocked_by":
        cycle = await _closed_cycle(conn, blocked_from=target.id, blocked_to=source.id)
        if cycle:
            names = [(await find_card(conn, ref)).key for ref in cycle]
            raise reject(
                CONFLICT,
                f"linking {source.key} to {target.key} closes a blocked_by cycle",
                details={"cycle": names},
            )
    row = await insert_link(conn, from_card=source.id, to_card=target.id, type=type)
    await touch(conn, card_id=source.id)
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


async def unlink(
    conn,
    *,
    from_ref: str,
    to_ref: str,
    type: str,
    actor_id: str,
    reason: str | None = None,
) -> LinkRow:
    """A link is a row, so undoing one is a delete — and nothing else (docs/03-notes).

    The delete, the `card.unlinked` audit row and the `cards.updated_at` bump land in one
    transaction. docs/02 says the un-doing "touches no other table", so no stage, no flag
    and no attempt moves here: a card that was parked by the `env` failure class becomes
    pickable because the graph changed, not because anything was edited around it.

    Five refusals, each named. A type the signature does not carry (`ILLEGAL_MOVE` naming
    `blocked_by`): docs/06's row and docs/02-rules both type the argument, so undoing a
    `parent`/`relates`/`split_from` row belongs to the splitting machinery that ships at
    M2 (docs/10), not to a tool that can delete a row nothing writes yet. A pair from two
    projects (`CONFLICT`, the same rule `link` enforces, so an undo cannot be used to
    launder a link out of a foreign pair). A link the board does not carry (`ILLEGAL_MOVE`
    naming every link this card **does** carry, each as a `to_card_key` and a `type` —
    docs/06 asks for that shape because a wrong `to_card_key` is the caller's own mistake
    to fix — and answering success for an undo of nothing would be a lie the next query
    cannot undo). And, for an agent, a link the bearer did not
    write (`LEVEL_REQUIRED`: docs/06's level column and docs/02-rules make "a link the bearer
    itself created" the L1 rule and everything else a human act). Authorship comes from
    `who_linked` — `card_links` has no creator column, so the audit row that landed with
    the link is that fact — and the refusal carries the author's **name**, because the
    caller's next move is to ask that human by name. The fifth is not about the graph: a
    `reason` over `limits.reason_chars` answers `BUDGET` with the measured length and the
    cap, because the reason is written into the feed and docs/06 caps every prose value a
    caller states — never a trimmed reason kept on the audit row.
    """

    source = await find_card(conn, from_ref)
    target = await find_card(conn, to_ref)
    if type not in UNLINK_TYPES:
        raise reject(
            ILLEGAL_MOVE,
            f"unlink_card removes a blocked_by link: a {type} link is written by the"
            " splitting machinery that ships at M2 (docs/10)",
            legal=sorted(UNLINK_TYPES),
        )
    if source.project_id != target.project_id:
        raise reject(
            CONFLICT,
            f"{source.key} and {target.key} belong to different projects",
            details={"from_project": source.project_id, "to_project": target.project_id},
        )
    recorded = [row for row in await links_of(conn, card_id=source.id) if row.to_card == target.id]
    if type not in [row.type for row in recorded]:
        raise reject(
            ILLEGAL_MOVE,
            f"{source.key} carries no {type} link to {target.key} to remove",
            details={
                # docs/06's row promises the refusal "names the links it **does** record,
                # since a wrong `to_card_key` is a caller mistake the caller can fix".
                # Link *types* alone cannot be acted on: a caller that asked for `KBN-9`
                # while the board carries one `blocked_by` link, to `KBN-7`, is told only
                # that its own argument was wrong, not what to pass instead.
                "recorded_from_this_card": [
                    {"to_card_key": key, "type": kind}
                    for key, kind in await link_targets(conn, card_id=source.id)
                ]
            },
        )
    # Both cards are in one project by here, so one settings read covers the pair.
    settings = await resolve(conn, source.project_id)
    if reason is not None:
        require_chars("card.reason", reason, settings.limits.reason_chars)
    mover_level = await agent_level(conn, project_id=source.project_id, actor_id=actor_id)
    if mover_level is not None:
        author = await who_linked(conn, from_card=source.id, to_card=target.id, type=type)
        if author != actor_id:
            written = await find_actor(conn, author) if author is not None else None
            raise reject(
                LEVEL_REQUIRED,
                f"an agent may remove only the links it created: {source.key}'s {type} link"
                f" to {target.key} was written by someone else",
                details={"written_by": written.name if written is not None else "nobody"},
            )
    removed = next(row for row in recorded if row.type == type)
    await delete_link(conn, from_card=source.id, to_card=target.id, type=type)
    await touch(conn, card_id=source.id)
    await publish(
        conn,
        module=MODULE,
        type="card.unlinked",
        project_id=source.project_id,
        card_id=source.id,
        actor_id=actor_id,
        payload={"type": type, "to_card": target.id, "reason": reason},
    )
    return removed


async def drop_blocked_by_to(conn, *, card_id: str, actor_id: str) -> list[str]:
    """The merged report's dead-edge removal (docs/07-merging, KBN-79).

    Removes every `blocked_by` row that **points at** `card_id` — the edges the
    successor cards hold on a card that is now merged — and nothing else. The
    write path is this module's because `card_links` is this module's table:
    `gitops.service.report` calls it inside the merged report's one transaction,
    the way the ledger asks `write_primary_branch` for the pointer half (docs/09's
    one write path). Each removal is the `unlink_card` precedent's three facts in
    one transaction — the delete, the successor's `updated_at` bump, and a
    `card.unlinked` row of the successor that carried the edge — with the shape's
    own "nothing was asked" reason: no caller stated one, and docs/07 names no
    event of its own for the removal.

    This is not `unlink` re-used: that function's guards are the tool's rules (an
    agent may remove only the link it wrote, the reason is the caller's capped
    prose, one edge per call), and the cleanup is the merge machinery's act — the
    reporter need not be the author of any edge. Eligibility never waits on it
    (docs/02: blocking is derived from the target's stage, not the row's
    presence), so what the removal cleans up is dead edges, and a successor is
    pickable whether or not this ran. The successors are read in id order, so the
    feed rows land in an order a test can pin, and each successor's event carries
    the merged card's project: a `blocked_by` pair from two projects is refused
    while the link is written (docs/06-conventions), so every edge pointing here
    is in this card's project by construction — the graph rule is read, not
    re-derived per row.
    """

    merged = await find_card(conn, card_id)
    removed: list[str] = []
    for successor in sorted(await linked_from(conn, card_id=card_id, type="blocked_by")):
        await delete_link(conn, from_card=successor, to_card=card_id, type="blocked_by")
        await touch(conn, card_id=successor)
        await publish(
            conn,
            module=MODULE,
            type="card.unlinked",
            project_id=merged.project_id,
            card_id=successor,
            actor_id=actor_id,
            payload={"type": "blocked_by", "to_card": card_id, "reason": None},
        )
        removed.append(successor)
    return removed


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


async def comments(conn, *, card_ref: str, limit: int | None = None) -> list[dict]:
    """This card's comments, newest first (docs/06 `get_comments`).

    A comment is an event row (03-notes): ``type='comment.added'``, payload
    ``{text}``. The read is scoped by the card's project (through ``find_card``),
    and a comment payload that does not hold the JSON docs/03 declares for it
    answers ``MALFORMED_COLUMN`` naming the card and the column, as a scan that
    refuses the whole read before any ``limit`` cut (06-conventions).

    The projection copies what it reads: each entry names the actor who wrote
    the comment (``actor_id``), the comment text (``text``) and the moment it
    was written (``created_at``). No verb of this build re-types an event
    row's payload — events are append-only — so the repair is repository-side.
    """
    card = await find_card(conn, card_ref)
    rows = await comments_for_card(conn, card_id=card.id)
    damaged: list[dict] = []
    result: list[dict] = []
    for row in rows:
        try:
            parsed = json.loads(row.payload)
        except (json.JSONDecodeError, TypeError):
            damaged.append({"card": card.key, "column": "payload"})
            continue
        if not isinstance(parsed, dict) or "text" not in parsed:
            damaged.append({"card": card.key, "column": "payload"})
            continue
        result.append(
            {
                "actor_id": row.actor_id,
                "text": parsed["text"],
                "created_at": row.created_at,
            }
        )
    if damaged:
        damaged.sort(key=lambda pair: (pair["card"], pair["column"]))
        first = damaged[0]
        plural = "" if len(damaged) == 1 else "s"
        raise reject(
            MALFORMED_COLUMN,
            f"this read {len(damaged)} comment payload{plural} that do not hold "
            f"the JSON docs/03 declares for them — {first['column']} of "
            f"{first['card']} among them",
            details={"malformed": damaged, "count": len(damaged)},
        )
    return result if limit is None else result[:limit]


async def blocking_open(conn, card_id: str) -> list[str]:
    """Blocked cards: an open `blocked_by` link whose target is not `done`."""

    targets = [row.to_card for row in await links_of(conn, card_id=card_id, type="blocked_by")]
    return await open_ids(conn, targets)


def _debriefed(row: AttemptRow) -> bool:
    """An attempt row that carries a debrief of its own.

    `post_debrief` writes the verdict into the row it closes and `complete` writes
    `outcome`; since KBN-67 the housekeeping sweep writes its `timeout` class and
    its summary there too, because the `attempt.debriefed` feed row is the copy of
    that fact and not its only home (docs/04). The close that still leaves all
    three columns empty is a human's hand release: `attempts.service.release`
    closes the row as `abandoned` with no fields and puts its `reason` only in the
    `attempt.released` payload, so there is nothing in that row to inline; the
    prose still reached the feed, and `payload` invents nothing.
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
        fields[column] = parse_column(column, fields[column], card_key=card.key)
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


def declared_commands(card: CardRow) -> list[str]:
    """The verification commands this card declares (docs/03 `verification`).

    One reader for the set both doors ask about. `attempts.service.complete`
    refuses an `outcome=success` report that leaves one of these unmentioned
    (docs/06 `INCOMPLETE_VERIFICATION`), and `move` into `review_queue` asks
    each of them for an ok verdict on the closed attempt's report (02-rules).
    The order is the card's own, so a refusal names a gap in the order the
    refiner wrote it. Read off the row, never a setting: no command string
    lives in config. A `verification` column that does not hold the docs/03
    shape answers `MALFORMED_COLUMN` naming the card and the column, because an
    unreadable declared set is not an empty one: both readers above would report
    a card with no gate to cover (docs/06 06-conventions, KBN-46).
    """

    damaged = _list_column("verification", card.verification, card_key=card.key)
    return [str(item["cmd"]) for item in damaged]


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
    # docs/06: `reason` is prose the caller states, so it has a cap like every
    # other prose value, and the cap is read from settings, not written here. It
    # is the widest prose cap on the board on purpose (docs/09): its job is to
    # stop a runaway dump reaching the feed, not to shorten a real explanation.
    # And it is a refusal, never a trim: the measured length and the cap come
    # back, and the card keeps no half a reason.
    require_chars("card.reason", reason, settings.limits.reason_chars)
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
        # `card_links` stores ids (docs/03) while a caller of the door speaks keys, so
        # this refusal names its blockers in the vocabulary it was asked in — the same
        # translation the claim guard made after KBN-14, and docs/06's rule that an id
        # in a refusal body is a fact the caller cannot act on. Only the naming changes:
        # which links count as blocking is `blocking_open`, untouched below it.
        blockers = await blocker_keys(conn, card_id=card.id)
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
        # That report is a stored JSON column, so the gate reads it through the one
        # guarded parse (docs/06-conventions, KBN-60): text that will not parse answers
        # `MALFORMED_COLUMN` naming the `card`, the `column` and the `attempt` whose text
        # is damaged, and **not** the `ILLEGAL_MOVE` below — that refusal's
        # `declared`/`not_ok` pair is built out of the very report the board cannot read,
        # so answering it would ship a verdict list the board made up. The consult covers
        # the one row this gate reads, its card's latest attempt: an earlier attempt that
        # parses does not rescue a damaged latest one, and an earlier damaged attempt does
        # not refuse a move the gate never looked at. A refused gate move writes nothing
        # of its own (docs/06-conventions): the card keeps its stage, and no `card.moved`
        # row is written below this point.
        declared = declared_commands(card)
        reported = {
            str(item.get("cmd")): bool(item.get("ok"))
            for item in parse_attempt_column(
                "verification_results",
                closed.verification_results,
                card_key=card.key,
                attempt_id=closed.id,
            )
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
        # docs/02: `done` reads the **ledger** of reported branch state, never a
        # repository — the column that says the state is `status`, and the report is the
        # caller's own act (docs/07: what stops a bad merge at M1 is review plus a human,
        # not this gate). The one exception is docs/04's `spike` label: for it the gate
        # reads "no branch row recorded at all", because a spike is research that needs no
        # branch and its output is a comment or a document. The exemption is conditioned on
        # "no row": a `spike` card that *did* register a branch is held to the normal rule —
        # the label exempts the branch, not the reporting (docs/02, verbatim) — so a spike
        # with an `open` report still cannot be done.
        #
        # The `spike` half of this condition is the only place the gate consults the
        # card's own `labels` column, and it is consulted **after** the ledger has
        # been read and found nothing merged (docs/06 06-conventions, KBN-49): a
        # merged report settles the gate on its own, so a `labels` column nobody can
        # parse stands in nobody's way and a card the ledger calls merged still
        # reaches `done`. With nothing merged the exemption genuinely needs that
        # column, so the parse goes through `parse_column` and text that will not
        # parse answers `MALFORMED_COLUMN` naming the card and the column — never
        # `ILLEGAL_MOVE`, whose `legal` set would send the caller off looking for
        # another stage while the only broken thing is a column, and never a reading
        # of unreadable labels as *not a spike*, which would settle a card's fate on
        # a value the board could not read. Keeping the call inside this condition is
        # what keeps that ordering: it is not a guard to hoist.
        rows = list(await branch_rows(conn, card_id=card.id))
        merged = [row for row in rows if row.status == "merged"]
        if card.branch is not None:
            merged = [row for row in merged if row.branch == card.branch]
        if not merged and not (
            SPIKE_LABEL in parse_column("labels", card.labels, card_key=card.key) and not rows
        ):
            # The sentence has to be true about the ledger the caller can go and read
            # (docs/06: a refusal carries `details` that let the caller act). A card may
            # carry reports for several branches, so "no merged branch for it" is false
            # whenever a **secondary** branch is merged and only the branch the pointer
            # names is not: with a pointer the gate asks for a merged report *on that
            # branch*, and the message says so. `details` then names the branch the card
            # points at and what the ledger really recorded, which is the pair of facts
            # behind the caller's two moves — report the pointer's state, or point the
            # card at the branch that carries the work.
            recorded = [{"branch": row.branch, "status": row.status} for row in rows]
            where = f" on {card.branch}" if card.branch is not None else " for it"
            raise reject(
                ILLEGAL_MOVE,
                f"{card.key} cannot be done: the ledger records no merged branch{where}",
                details={"card_branch": card.branch, "recorded": recorded},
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
    within a priority band, to prevent starvation).

    This is a **scan** in the sense docs/06 06-conventions means (KBN-50): it
    consults the `flags` column once per row to drop the `needs_human` cards, so
    one `ready` card it reaches whose `flags` text will not parse refuses the
    whole queue `MALFORMED_COLUMN`, naming every damaged row in one refusal —
    never `NO_TASK`, which the caller of this function would raise on the empty
    list, and never the pick the readable rows alone would hand back. `NO_TASK` is
    a claim about the board, and a scan that refused to read its rows cannot make
    it. A card an open `blocked_by` link holds is out of the queue before its
    column is parsed, so damage on a blocked card does not shut a pick; no other
    stage and no other column is consulted here.
    """

    rows = await list_cards(conn, project_id=project_id, stage="ready")
    scan = ScanColumns()
    chosen: list[CardRow] = []
    for row in rows:
        if await blocking_open(conn, row.id):
            continue
        flags = scan.parse("flags", row.flags, card_key=row.key)
        if flags is None:
            continue
        if flags.get("needs_human") is True:
            continue
        if level is not None and row.min_level > level:
            continue
        if domains and row.domain not in domains:
            continue
        chosen.append(row)
    scan.refuse()
    return sorted(chosen, key=lambda row: (row.priority, row.created_at, row.number))


async def list_stage(
    conn,
    *,
    project_ref: str,
    stage: str | None = None,
    domain: str | None = None,
    label: str | None = None,
    flag: str | None = None,
    limit: int | None = None,
) -> list[CardRow]:
    """docs/06 `list_cards` selection: the queue in queue order, blocked cards
    dropped from the live stages (`unblocked_only=true`, always), narrowed by
    domain, label and flag, and cut at `limit` — the queue's own order decides
    what a cut keeps. Filters narrow the queue, they never replace it: the
    exclusion above and the repo's queue ordering run regardless of any filter,
    and `limit` cuts what survives all of them.

    `project_ref` is required — a name or an id, addressed the way every other
    card read addresses a project — because an unscoped listing is not a feature
    these docs designed (docs/06 `list_cards`) but a caller that forgot to say
    which project it means. With no default to fall back on, the label
    vocabulary below can only ever be the named project's.

    The two name filters resolve against sets the board knows, each refused by
    its own code (06-conventions) rather than answered with an empty list:
    `flag` against the closed set `flag_card` writes — `blocked_by` is a link,
    not a flag (02-rules), so it is not filterable and the exclusion above is
    exactly where that fact decides — and `label` against the labels this
    project's cards actually carry, M1 keeping no label registry to resolve
    against. A label resolves **before** anything narrows, so an unresolved
    name refuses even when some other filter would have emptied the answer; a
    name that resolves but survives no filter answers the empty list, because
    that is a true fact about the board while an unresolved name is a typo.

    A `label` or `flag` filter turns this read into a **scan** in the sense
    docs/06 06-conventions means (KBN-50): it consults a JSON column once per row,
    so one row it reaches whose stored text will not parse refuses the whole
    listing `MALFORMED_COLUMN`, with `details.malformed` naming **every** damaged
    row and `details.count` their number — no partial listing, and no empty list
    standing in for rows the board could not read. The order inside that scan is
    decided here rather than left to whatever the code happens to do first: the
    closed-set `flag` check answers **before** any column is read (the flag set is
    a registry, no scan can change it, and an ask already wrong by its argument
    should not pay for a read to learn so); damaged `labels` **outrank**
    `UNKNOWN_LABEL`, whose `legal` and `details.known` are built out of exactly
    the unreadable rows, so answering that refusal would ship a vocabulary the
    board made up; and damage **outranks** the `limit` cut, because the consult
    runs where the filters run. A listing that types neither filter consults no
    JSON column at all — the compact row `list_rows` projects parses none — so it
    still answers over a project whose rows hold damaged text.
    """

    project_id = (await find_project(conn, project_ref)).id
    if flag is not None and flag not in FLAG_KEYS:
        raise reject(
            UNKNOWN_FLAG,
            f"flag {flag} is not defined; the flags this board writes are "
            f"{sorted(FLAG_KEYS)} (`blocked_by` is a link, not a flag, and a "
            "card an open link holds is already out of the answer)",
            legal=sorted(FLAG_KEYS),
            details={"flag": flag, "known": sorted(FLAG_KEYS)},
        )
    scan = ScanColumns()
    rows = await list_cards(conn, project_id=project_id, stage=stage)
    if stage in ("ready", "in_progress", "review_queue", "in_review"):
        rows = [row for row in rows if not await blocking_open(conn, row.id)]
    if domain is not None:
        rows = [row for row in rows if row.domain == domain]
    unresolved: str | None = None
    vocabulary: list[str] = []
    if label is not None:
        # The vocabulary read reaches every row of the named project, stage or
        # domain filter or none, so damaged `labels` cannot hide behind a cut.
        vocabulary = await distinct_labels(conn, project_id=project_id, scan=scan)
        # An unresolved label is remembered here and answered after the scan is
        # read: a scan that found damage refuses `MALFORMED_COLUMN` before it can
        # answer `UNKNOWN_LABEL`, whose `legal` and `known` lists are built out of
        # exactly the rows the board could not read (docs/06, KBN-50). Deferring it
        # also lets a `flag` filter run its own consult, so one refusal names the
        # damage of both columns of one ask.
        if label not in vocabulary:
            unresolved = label
        rows = [
            row
            for row in rows
            if label in (scan.parse("labels", row.labels, card_key=row.key) or [])
        ]
    if flag is not None:
        rows = [
            row
            for row in rows
            if (scan.parse("flags", row.flags, card_key=row.key) or {}).get(flag)
        ]
    scan.refuse()
    if unresolved is not None:
        raise reject(
            UNKNOWN_LABEL,
            f"label {unresolved} is carried by no card of {project_ref}; the "
            f"labels {project_ref} carries are {vocabulary}",
            legal=vocabulary,
            details={"label": unresolved, "known": vocabulary},
        )
    return rows[:limit] if limit is not None else rows


async def list_rows(
    conn,
    *,
    project_ref: str,
    stage: str | None = None,
    domain: str | None = None,
    label: str | None = None,
    flag: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """docs/06 `list_cards` rows: compact, and never a description.

    The queue is what an agent scans before it picks, so the columns it selects on
    are the whole answer — descriptions belong to `get_card`, one card at a time.
    Both doors call this one function; neither builds rows of its own.

    `project_ref` is required (docs/06 `list_cards`): these are one project's
    rows, so the projection stays at the five fields the row names and carries no
    project of its own — a key already says which project a card belongs to (03:
    `key = prefix || '-' || number`).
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
            label=label,
            flag=flag,
            limit=limit,
        )
    ]


async def _viewer_lang(conn, viewer: ActorRow) -> str:
    """The language the translation badge reads (docs/08: the **user's** `default_lang`).

    The recorded reading (KBN-82, filing picture 5): in single-user mode — the
    mode docs/08 "Auth" calls a first-class supported one — the badge reads the
    viewing human's own `default_lang`, the row `kabanai human add --lang`
    wrote. A bearer that carries no humans row (an agent) has no viewing
    language, and the answer to that fact is the schema default the humans
    column itself declares (`actors.models.DEFAULT_LANG`), not one invented
    here and not a refusal: the badge is a display fact, and the board read is
    not a human-only door (docs/09: no new auth shape on this route).
    """

    human = await find_human(conn, viewer.id)
    return human.default_lang if human is not None else DEFAULT_LANG


async def _lease_indicator(conn, *, card_id: str) -> dict[str, Any] | None:
    """The card's live lease as the indicator renders it, or None when none is live.

    The recorded reading (KBN-82, filing picture 3): the indicator reads the
    **live lease** — `attempts.repo.live_lease`, the one query docs/03-notes
    gives ("`status='leased' AND lease_expires_at > now`") — and not the
    `assignee_actor_id` mirror: docs/03:104 names the mirror "UI convenience
    only", and the indicator owes a TTL countdown (docs/08: "who works, TTL
    countdown") that the mirror does not carry. The holder is named, because
    docs/08 says "who works" and an id is not a name a human reads.
    """

    lease = await live_lease(conn, card_id=card_id)
    if lease is None:
        return None
    holder = await actor_row(conn, lease.actor_id)
    return {
        "actor_id": lease.actor_id,
        "actor_name": holder.name,
        "lease_expires_at": lease.lease_expires_at,
    }


async def _branch_stale(conn, *, card: CardRow) -> bool:
    """The branch-staleness badge: docs/08's "reported branch state older than
    the card's last attempt", read the way the ledger keeps it (07-layout).

    The recorded readings (KBN-82, filing picture 4):

    * **which state** — the ledger row of the card's **primary** branch
      (`cards.branch`, the first link, what the `done` gate reads): a card
      carries one reported branch state as far as the board is concerned, and
      a stacked secondary branch is a ledger fact, not the card's state. A
      card with no branch, or a branch never reported (`reported_at` NULL —
      `link_branch` records the link, `report_branch_state` is what moves the
      stamp), has no reported state to be old and carries no badge.
    * **which attempt timing** — the last attempt's `started_at`: the newest
      attempt `latest_attempt` answers (`for_card` orders by `started_at`
      descending), and `started_at` is the timing that exists on every row —
      `ended_at` is NULL on a live attempt — while a report older than the
      attempt's start cannot reflect its work, which is exactly what the badge
      says. A card that never attempted has no last attempt to be newer than,
      and carries no badge.

    The comparison is the TEXT stamp comparison docs/03-notes designs: both
    stamps carry microseconds and an explicit +00:00 offset, so lexicographic
    order is chronological order (`core.dtime`).
    """

    if card.branch is None:
        return False
    ledger = await branch_rows(conn, card_id=card.id, branch=card.branch)
    reported = ledger[0].reported_at if ledger else None
    if reported is None:
        return False
    latest = await latest_attempt(conn, card_id=card.id)
    if latest is None:
        return False
    return reported < latest.started_at


def _translation_state(i18n: dict, *, canonical_hash: str | None, lang: str) -> dict[str, Any]:
    """The display-only translation state (docs/08 Board, docs/10 M3).

    Up-to-date when `i18n[lang].src_hash == canonical_hash` (docs/03:97,103 —
    `canonical_hash` is "sha256(title_en+description_en), i18n staleness");
    then the entry's title is what the page renders, and an entry holding no
    title renders the English, the fallback the page owes every card without a
    translation. The recorded readings (KBN-82, filing picture 5):

    * an entry that **exists but holds no verifiable `src_hash`** (or a card
      whose `canonical_hash` the board does not hold) reads **stale**: the
      board cannot prove a freshness it cannot compare, and the badge is the
      honest answer to a translation whose currency is unknown.
    * an entry that **does not exist at all** is **not** stale: a "stale
      translation" badge on a card that was never translated would claim a
      translation that never existed. docs/08:12-13's "else English + stale
      badge" is read narrowly here — the badge marks a translation that is out
      of date, not the absence of one — and the ambiguity is recorded on the
      card rather than implemented both ways (docs/08's own M5 wording, "stale
      badges real", is what the service-backed badge will settle).

    `translation.mode` stays `off` (config default): the badge is display-only,
    and with no translation job running every card reads the no-entry case.
    """

    entry = i18n.get(lang)
    if entry is None:
        return {"stale": False, "title": None}
    up_to_date = canonical_hash is not None and entry.get("src_hash") == canonical_hash
    if up_to_date:
        return {"stale": False, "title": entry.get("title")}
    return {"stale": True, "title": None}


async def board_rows(
    conn,
    *,
    project_ref: str,
    stage: str | None = None,
    viewer: ActorRow,
) -> list[dict[str, Any]]:
    """The board page's read (docs/08 "Board"): the queue rows plus the four
    live-board facts the page renders — the blocker count, the live lease
    indicator, the branch-staleness badge and the translation state.

    The shape this extension took, recorded on KBN-82: it **extends the
    existing projection read** rather than standing beside it as a sibling.
    The route the page reads (`GET /projects/{ref}/cards`) is pinned at the
    source by `tests/test_ui_skeleton.py`, docs/08 names one board surface, and
    a second route would be a second door to one view. The extension is one
    service call — the page's read goes through here and nowhere else — and
    every fact below is read through the repo of the module that owns the table
    (docs/09's split rules read backwards: cross-module **reads** are fine, and
    no second query path is built beside the ones that already exist):

    * **blocker_count** — `blocking_open`, the same read `pickable` and the
      claim guard sit on: the open `blocked_by` edges, counted. The count
      semantics docs/06 and docs/04 give — an edge counts while its target is
      not `done` (filing picture 6) — are that read's semantics, not a new one.
    * **lease** — `_lease_indicator`, the live lease, named.
    * **branch_stale** — `_branch_stale`, the report against the last attempt.
    * **translation** — `_translation_state` over the `i18n` column, in the
      viewer's language (`_viewer_lang`).

    The per-card reads are the ones the queue reads already make (`list_stage`
    itself consults `blocking_open` per row); a board-sized batch would be a
    second query path beside them, and the board is one project's queue at a
    time. The `i18n` consult makes this read a **scan** in the docs/06
    06-conventions sense (KBN-50): one damaged column refuses the whole
    listing through `ScanColumns`, naming every damaged row — never a partial
    board, and never "no translation" standing in for rows the board could not
    read. The `None` placeholder below is that order made visible: a row whose
    `i18n` will not parse carries `None` here and is never returned, because
    `scan.refuse()` answers before the listing does.
    """

    rows = await list_stage(conn, project_ref=project_ref, stage=stage)
    lang = await _viewer_lang(conn, viewer)
    scan = ScanColumns()
    board: list[dict[str, Any]] = []
    for row in rows:
        dump = row.model_dump(mode="json")
        dump["blocker_count"] = len(await blocking_open(conn, card_id=row.id))
        dump["lease"] = await _lease_indicator(conn, card_id=row.id)
        dump["branch_stale"] = await _branch_stale(conn, card=row)
        i18n = scan.parse("i18n", row.i18n, card_key=row.key)
        dump["translation"] = (
            _translation_state(i18n, canonical_hash=row.canonical_hash, lang=lang)
            if i18n is not None
            else None
        )
        board.append(dump)
    scan.refuse()
    return board
