"""Rules for reviews (docs/02 Reviews, docs/06 `record_review`, docs/03-notes).

One module owns the review verdict: the `review.done` event the bus registers
to it, and the routing the 02-review rules name. A review writes no table of
its own — docs/03 stores reviews as event rows and keeps no reviews table in
v1 — so this module has no `repo.py` and no `models.py` (docs/09's layout, as
amended by KBN-73): the verdict is the event row, published through the bus
with the registered shape, and every write the routing needs belongs to the
module that owns it (docs/09's one write path) — `cards.service.comment` for
the per-item notes, `cards.service.move` for the stage, `cards.service.
raise_level` for the escalation the budget charge can raise, after
`attempts.service.failures_at_level` counts. The counting query already reads
`review.done` rows with `verdict == "fail"` and attributed to the level of
whoever produced the reviewed attempt; this module changes none of it.

The tool executes nothing. docs/07's verification gate names the reviewer's
first act — re-running the card's `verification` commands on the branch — and
that act is the reviewer's own terminal work: the commands are on the card
exactly so reviewers never improvise, and `record_review` takes the verdicts
the reviewer judged (the narrower reading KBN-73 recorded).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...core.errors import (
    CONFLICT,
    ILLEGAL_MOVE,
    LEVEL_REQUIRED,
    MALFORMED_ARGUMENT,
    ROLE_REQUIRED,
    reject,
)
from ...events.bus import publish
from ..actors.service import level_of, role_of
from ..attempts.service import failures_at_level, find_attempt
from ..cards.columns import parse_column
from ..cards.service import (
    REVIEWER_ROLES,
    agent_level,
    comment,
    find_card,
    move,
    raise_level,
)
from ..projects.service import resolve
from .events import MODULE

#: docs/02-reviews: "Overall verdict = all pass", and docs/03-notes: the budget
#: query counts `review.done` events whose verdict is `fail`. Two words, named
#: here once — the way `attempts.service` names its routing table — because a
#: third word would be a verdict the counting query silently ignores.
VERDICT_PASS = "pass"
VERDICT_FAIL = "fail"
VERDICTS: frozenset[str] = frozenset({VERDICT_PASS, VERDICT_FAIL})

#: The one `risk` value that holds an agent review back: docs/02-reviews gives
#: `risk=high` a human reviewer. The value is one of `cards.models.RISK_LEVELS`;
#: named here once, the way `attempts.service` names the label its routing reads.
RISK_HUMAN = "high"


def _broken_item(item: Any) -> str | None:
    """The part of a review item that fails the grammar docs/06 types it with.

    docs/06's row types an item `{id, pass, note?}`: `id` the acceptance id the
    verdict names (docs/04: review verdicts reference ids), a non-empty string;
    `pass` a real boolean; `note` absent or a non-empty string. Each part is
    asked for separately so the refusal names one part and shows the item as
    sent — the `attempts.service._broken_field` precedent — and nothing is
    coerced: a `"true"` in the `pass` slot is a type no door of this board
    produces, and guessing it would record a verdict nobody gave.
    """

    parts: Mapping[str, Any] = item if isinstance(item, Mapping) else {}
    item_id = parts.get("id")
    if not isinstance(item_id, str) or not item_id:
        return "id"
    if not isinstance(parts.get("pass"), bool):
        return "pass"
    if "note" in parts:
        note = parts["note"]
        if not isinstance(note, str) or not note:
            return "note"
    return None


async def record(
    conn,
    *,
    card_ref: str,
    attempt_ref: str,
    items: list[dict],
    verdict: str,
    actor_id: str,
) -> dict[str, Any]:
    """`record_review`: one review of one attempt, filed in the caller's one
    transaction (docs/06 `record_review`, docs/02 Reviews).

    The ruling this function is built on is the one KBN-73 recorded: the tool
    **executes nothing**. docs/07's verification gate names the reviewer's
    first act — re-running the card's `verification` commands on the branch —
    and that act is the reviewer's own terminal work; this function takes the
    verdicts the reviewer judged and owns the routing 02-reviews names. A
    failed review returns the card to `ready` and attaches the per-item notes
    as comments, and charges the attempt budget of the level of whoever
    produced the reviewed attempt: the `review.done` event carries
    `attempt_id`, the counting query already counts it, and **no second
    attempt row is created**; exhaustion raises `min_level` in this same
    transaction, the check `post_debrief` and the sweep make after every
    charge. An all-pass review moves the card on the 02 diagram's only arrow
    out — `in_review → done` — through `cards.service.move`, so the ledger
    gate of `done` still applies: a pass filed before the merged report is
    refused by that gate, and the one transaction rolls the review back with
    it.

    Which stage a review lands in is the board's own guards' answer, not a rule
    of this function: no stage guard is held here, and none is invented. The
    move a fail review names (`ready`) is legal from `in_review`, `refinement`
    and `in_progress`; `in_progress` is shut to a reviewer by the ownership
    rule (`cards.service.move` names only the lease holder or the last
    attempt's actor, and that actor is the producer, whom the rule above
    refuses), so a fail filing lands from `in_review` or from a card parked in
    `refinement` — where it routes exactly as one anywhere else, the recorded
    decision of KBN-73's review: the 02-review rules name no stage, and a
    guard invented for one corner would be a rule the docs do not state. The
    other stages refuse by the move's legality, the pass side by the ledger
    gate (`done` is legal from `in_review` alone), and every refusal rolls the
    review back with it: the one transaction holds the event, the comments and
    the move together. The `move_stage` `in_review` gate is the door that
    admits a reviewer; this is the review itself.

    The ask is read before the board: an empty `items` list names no verdict
    (the empty-ask family: KBN-45, KBN-71), an item outside the grammar
    docs/06 types it with is refused naming its index and field, a verdict
    outside the two words 02-reviews gives is `ILLEGAL_MOVE` with the legal
    set, and a verdict the items contradict is `MALFORMED_ARGUMENT` — 02 gives
    the overall verdict as all pass, so the two arguments of one ask may not
    disagree. Every refusal writes nothing and the reviewer files again.

    The writes belong to the modules that own them (docs/09's one write path):
    the verdict is this module's event; the notes are `cards.service.comment`
    rows, each capped as the subject `card.comment` is, so a long verdict
    splits into comments and is never cut (docs/09-config); the stage is
    `cards.service.move`; the escalation is `cards.service.raise_level`. The
    move and the escalation are attributed to the reviewer — the actor who
    performed the routing — while the charge itself is the producer's: the
    budget leg is keyed to the level of whoever produced the reviewed attempt
    (docs/03-notes), and a human producer has no level ladder to escalate
    along (02-attempt-budget), so the check is the agent's alone.
    """

    if not items:
        raise reject(
            MALFORMED_ARGUMENT,
            "the review named no item verdicts; 02-reviews reviews against the "
            "acceptance items, one verdict each, and an empty list carries none",
            details={"items": items},
        )
    for index, item in enumerate(items):
        field = _broken_item(item)
        if field is not None:
            raise reject(
                MALFORMED_ARGUMENT,
                "a review item is {id, pass, note?} with a non-empty id, a boolean "
                f"pass and an optional non-empty note; item {index} fails on {field}",
                details={"index": index, "item": item, "field": field},
            )
    if verdict not in VERDICTS:
        raise reject(
            ILLEGAL_MOVE,
            f"verdict must be one of {sorted(VERDICTS)}: 02-reviews gives the "
            "overall verdict as all pass, and 03-notes counts the other word",
            legal=sorted(VERDICTS),
        )
    failing = [str(item["id"]) for item in items if not item["pass"]]
    derived = VERDICT_FAIL if failing else VERDICT_PASS
    if verdict != derived:
        raise reject(
            MALFORMED_ARGUMENT,
            "the overall verdict is all pass (02-reviews), and the items of this "
            f"ask say {derived} while the verdict says {verdict}",
            details={"verdict": verdict, "derived": derived, "failing": failing},
        )
    card = await find_card(conn, card_ref)
    attempt = await find_attempt(conn, attempt_ref)
    if attempt.card_id != card.id:
        raise reject(
            CONFLICT,
            f"attempt {attempt.id} was produced on another card, not {card.key}",
            details={"card": card.key, "attempt": attempt.id},
        )
    if attempt.actor_id == actor_id:
        # docs/02: a reviewer may not be the same actor that produced the
        # attempt. The `move_stage` `in_review` gate refuses the producer at
        # the door; this is the same rule read where the review is filed,
        # because the review names the attempt, not the stage move.
        raise reject(
            ILLEGAL_MOVE,
            f"a reviewer may not be the actor that produced the attempt ({attempt.id})",
        )
    settings = await resolve(conn, card.project_id)
    level = await agent_level(conn, project_id=card.project_id, actor_id=actor_id)
    if level is not None:
        if level < settings.stage.in_review:
            raise reject(
                LEVEL_REQUIRED,
                f"reviewing {card.key} needs level {settings.stage.in_review}; "
                f"the actor is at {level}",
                details={"required": settings.stage.in_review, "actual": level},
            )
        # docs/02-reviews: `risk=high` requires a human. The flag column is
        # read through the guarded parse (docs/06-conventions, KBN-49): damaged
        # text answers `MALFORMED_COLUMN`, never a reading of the risk as low.
        flags = parse_column("flags", card.flags, card_key=card.key)
        if flags.get("risk") == RISK_HUMAN:
            raise reject(
                ROLE_REQUIRED,
                f"{card.key} is risk={RISK_HUMAN}; 02-reviews requires a human "
                "reviewer for it",
                details={"risk": RISK_HUMAN},
            )
    else:
        role = await role_of(conn, project_id=card.project_id, actor_id=actor_id)
        if role not in REVIEWER_ROLES:
            raise reject(
                ILLEGAL_MOVE,
                "a human reviewer must be a maintainer or an owner of the project",
            )
    await publish(
        conn,
        module=MODULE,
        type="review.done",
        project_id=card.project_id,
        card_id=card.id,
        attempt_id=attempt.id,
        actor_id=actor_id,
        payload={
            "attempt_id": attempt.id,
            "verdict": verdict,
            "items": [
                {
                    "id": str(item["id"]),
                    "pass": bool(item["pass"]),
                    **({"note": str(item["note"])} if "note" in item else {}),
                }
                for item in items
            ],
        },
    )
    if verdict == VERDICT_FAIL:
        # 02-reviews: a failed review attaches the per-item notes as comments.
        # Each note is a comment of its own, through the module that owns them
        # and capped as the subject `card.comment` is (docs/09-config): a long
        # verdict splits into comments and is never cut, and an over-cap note
        # refuses the whole filing with `BUDGET` before any of it is written.
        for item in items:
            note = item.get("note")
            if note:
                await comment(
                    conn,
                    card_ref=card.id,
                    actor_id=actor_id,
                    text=f"review note [{item['id']}]: {note}",
                )
        destination = "ready"
        reason = f"failed review of attempt {attempt.id}"
    else:
        destination = "done"
        reason = f"passed review of attempt {attempt.id}"
    await move(
        conn,
        card_ref=card.id,
        actor_id=actor_id,
        to_stage=destination,
        reason=reason,
    )
    if verdict == VERDICT_FAIL:
        # The charge 02-reviews names, counted by the query that already reads
        # `review.done` (docs/03-notes) and escalated here the way
        # `post_debrief` and the sweep escalate after every charge.
        producer_level = await level_of(
            conn, project_id=card.project_id, actor_id=attempt.actor_id
        )
        if producer_level is not None:
            failures = await failures_at_level(conn, card_id=card.id, level=producer_level)
            if failures >= settings.escalation.attempt_budget_per_level:
                await raise_level(
                    conn, card_ref=card.id, actor_id=actor_id, failures=failures
                )
    settled = await find_card(conn, card.id)
    return {"key": settled.key, "verdict": verdict, "stage": settled.stage}