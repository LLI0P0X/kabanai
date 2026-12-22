"""Structured rejections (docs/06-conventions).

Every refusal carries a code, a human-readable message, the legal set where
one applies, and measured-vs-cap numbers for budget violations. Nothing is
ever silently truncated.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class RejectionCode(StrEnum):
    """Every code docs/06 names, and nothing else.

    The Conventions section lists eight codes the board's own rules answer
    (`NO_TASK, ALREADY_CLAIMED, ILLEGAL_MOVE, LEVEL_REQUIRED, NOT_LEASE_HOLDER,
    STALE_LEASE, UNKNOWN_CARD, BUDGET`), then "the ones the transports need to
    name an id rather than guess" — `UNKNOWN_ATTEMPT`, `UNKNOWN_ACTOR`,
    `UNKNOWN_PROJECT`, `UNKNOWN_TOKEN`, `SCOPE_DENIED`, `ROLE_REQUIRED`,
    `CONFLICT`. `BUSY` comes from the same list, from the paragraph that says a
    refusal of the *store* gets a named code too — `core.db` raises it when the
    driver will not hand over its write lock in `database.busy_timeout_ms`, and
    it is the one code no service raises itself. `NOT_IMPLEMENTED` came from the
    tool table's declared-boundary rows, which named it as their answer; that
    list emptied when M2 built the last grant behind it (KBN-79), and the code
    stays, as docs/06's Conventions state, for the boundaries a later milestone
    may declare.
    `MALFORMED_ARGUMENT` is the code the Conventions list gained on 2026-10-31
    (KBN-29): that list named nothing for an argument that does not fit the
    grammar the argument itself is declared with, so the hole was filled in
    docs/06 first and this entry cites that row rather than coining a name here.
    It refuses the caller's own value, at whichever layer reads that argument's
    grammar: a reported verification result with no verdict slot, or a verdict
    slot that is not a verdict — its `details` carry the rejected entry and the
    expected order, with `legal` carrying the verdict words the slot accepts —
    and, since KBN-45 widened that Conventions row to the service case, an
    `update_card` whose `fields` names no field. That second refusal holds the
    card, so its `legal` is the editable set rather than a word list and its
    `details` add nothing: the caller's fix is to name a field. A third case,
    named by that Conventions paragraph on 2026-10-31 (KBN-46), is a `fields`
    value for one of the four list columns that is a real list instead of JSON
    text, or text that parses into a shape docs/03 does not declare for that
    column; it raises before `write_fields` runs, and its `details` carry
    `field`, `expected` and `received` with no `legal` — the field is named
    right, only its value is wrong. No silent
    success either way — the empty edit would otherwise write a `card.updated`
    row listing no fields and bump `cards.updated_at` beside it. A fourth case,
    named by that Conventions paragraph on 2026-11-01 (KBN-38), is an *item* of a
    `complete_attempt` `verification_results` report that cannot say how a command
    went — no `ok` at all, an empty `cmd` or `output_ref`, or a string in the `ok`
    slot, which no door of this board produces because the transport case above
    turns the verdict words into a boolean before it calls the service. That
    refusal is read by `attempts.service.complete` for every outcome, before the
    attempt row closes and before any part of the report is stored, so the lease
    stays live and the same `attempt_id` can be completed with a well-formed item;
    its `details` carry `index`, `item` and `field`, with no `legal` — at this
    layer the caller's fix is a boolean rather than a verdict word, and the closed
    word set belongs to the terminal's `cmd|ok|output_ref` grammar the transport
    case owns. Shape is all this case asks: whether the report *covers* the card's
    declared commands is `INCOMPLETE_VERIFICATION`, and a command nobody declared
    is stored rather than refused.
    `MALFORMED_COLUMN` joined the
    same list on 2026-10-31 (KBN-46), named by a docs/06 Conventions paragraph
    of its own before any service answered with it: it is the read side of that
    same fact, the JSON text a card column already holds not parsing into the
    shape docs/03 declares for it. Reusing `MALFORMED_ARGUMENT` was considered
    and rejected — this refusal is not about the caller's argument, which was
    fine, and that code would send the caller back over a call that needs no
    change — as was `ILLEGAL_MOVE`, since nothing here is a move to undo. Its
    `details` carry the `card` and the `column`, which is what the caller
    repairs: a replacement `update_card` carrying well-formed text for that
    column, because a replacement writes no reading of the value it overwrites.
    A read never hands back broken text in a list's place, and never leaves the
    column out of the answer.
    `UNKNOWN_FLAG` and `UNKNOWN_LABEL` joined
    the same list on 2026-10-31 (KBN-43), named by the docs/06 Conventions
    paragraph before any handler answered with them: they name an unresolved
    *filter value* of `list_cards` rather than an id — `flag` against the
    closed flag set of `flag_card`, `label` against the labels this project's
    cards actually carry — and their `details` carry the rejected value and
    the `known` list, with `legal` repeating it, the shape the flag refusals
    of `cards.service.flag` already give. `INCOMPLETE_VERIFICATION` joined the
    same list on 2026-10-31 (KBN-33), named by the docs/06 `complete_attempt`
    row and a Conventions paragraph of its own before any service answered with
    it: it refuses an `outcome=success` report whose `verification_results`
    never name a command this card's `verification` column declares — neither an
    argument's grammar nor the store, but the *coverage of a report*. It raises
    before the attempt row closes, so the lease stays live and the actor
    completes the same `attempt_id` with the full report; its `details` carry
    `missing` and `declared`, the pair the `review_queue` entry gate already
    names. Only `success` is asked (a `failure` or `partial` closes uncovered by
    design, docs/02 routing), and presence is not verdict: an entry honestly
    reported `ok: false` closes, because the demand that each declared command
    passed belongs to the `review_queue` door. Nothing here was invented on this side of
    the wire for the job services either: docs/06 reserved `NO_JOB` for them
    and kept it out of this enum "until those routes exist" — they exist now
    (KBN-93), so `NO_JOB` joined the list the reservation already named, and
    the claim route of the served contract at the end of docs/06 answers it on
    an empty queue. `UNKNOWN_JOB` joined the same day in the id-naming family:
    a job id the queue never made is the jobs routes' sibling of
    `UNKNOWN_ATTEMPT`, and the contract's rule that every refusal on those
    routes carries a named code leaves it nowhere else to land. An answer that
    fits nothing in this list is a refusal without a code, and that is a bug
    worth naming, not a code to coin quietly.

    `NOT_A_BOARD` joined the list on 2026-12-10 (KBN-70), named by the docs/06
    Conventions entry before any code answered with it: the file the board path
    names is not a board — no file there, bytes that are not a SQLite database,
    or a SQLite file carrying no `alembic_version` table — and `core.db`
    refuses it at the one place every open passes, carrying the `path` it tried
    in `details`. Like `BUSY` it is a refusal of the *store*, not of the board,
    raised before any board state is read: the caller can name nothing about
    any card, because the board was never opened. What it replaces is the empty
    store — a path resolved against the process CWD, or a migration
    placeholder — whose first lookup answered `UNKNOWN_CARD` or
    `UNKNOWN_PROJECT` for a board the caller never opened. Only the migration
    builds a board; a refused open never creates the file or its parent
    directory, and no verb upgrades a board to make itself answer.

    `BAD_CREDENTIALS` joined the list on 2026-12-22 (KBN-96), named by the
    docs/06 Conventions entry before any service answered with it — the
    `NO_JOB` shape of a reservation or a hole filled when the mechanism
    lands: the login door's refusal, the name and password presented matching
    no stored login in `humans.auth_hash`. It refuses one act and names no
    half: an unknown name, an agent name, a human with no password set and a
    wrong password all answer the same code with the same message, because a
    refusal that said which half failed would be a user-existence oracle (the
    card's recorded reading). A stored stamp that will not parse refuses the
    same way — the column carries text, and text that names no verifiable
    hash verifies nothing (`core/passwords.py` answers False, never a
    traceback).
    """

    NO_TASK = "NO_TASK"
    NO_JOB = "NO_JOB"
    ALREADY_CLAIMED = "ALREADY_CLAIMED"
    ILLEGAL_MOVE = "ILLEGAL_MOVE"
    LEVEL_REQUIRED = "LEVEL_REQUIRED"
    NOT_LEASE_HOLDER = "NOT_LEASE_HOLDER"
    STALE_LEASE = "STALE_LEASE"
    UNKNOWN_CARD = "UNKNOWN_CARD"
    UNKNOWN_ATTEMPT = "UNKNOWN_ATTEMPT"
    UNKNOWN_JOB = "UNKNOWN_JOB"
    UNKNOWN_FLAG = "UNKNOWN_FLAG"
    UNKNOWN_LABEL = "UNKNOWN_LABEL"
    BUDGET = "BUDGET"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    UNKNOWN_TOKEN = "UNKNOWN_TOKEN"
    BAD_CREDENTIALS = "BAD_CREDENTIALS"
    UNKNOWN_PROJECT = "UNKNOWN_PROJECT"
    UNKNOWN_ACTOR = "UNKNOWN_ACTOR"
    ROLE_REQUIRED = "ROLE_REQUIRED"
    SCOPE_DENIED = "SCOPE_DENIED"
    CONFLICT = "CONFLICT"
    BUSY = "BUSY"
    MALFORMED_ARGUMENT = "MALFORMED_ARGUMENT"
    MALFORMED_COLUMN = "MALFORMED_COLUMN"
    INCOMPLETE_VERIFICATION = "INCOMPLETE_VERIFICATION"
    NOT_A_BOARD = "NOT_A_BOARD"


# One name per code: services pass these to `reject`, never a string literal.
NO_TASK = RejectionCode.NO_TASK
NO_JOB = RejectionCode.NO_JOB
ALREADY_CLAIMED = RejectionCode.ALREADY_CLAIMED
ILLEGAL_MOVE = RejectionCode.ILLEGAL_MOVE
LEVEL_REQUIRED = RejectionCode.LEVEL_REQUIRED
NOT_LEASE_HOLDER = RejectionCode.NOT_LEASE_HOLDER
STALE_LEASE = RejectionCode.STALE_LEASE
UNKNOWN_CARD = RejectionCode.UNKNOWN_CARD
UNKNOWN_ATTEMPT = RejectionCode.UNKNOWN_ATTEMPT
UNKNOWN_JOB = RejectionCode.UNKNOWN_JOB
UNKNOWN_FLAG = RejectionCode.UNKNOWN_FLAG
UNKNOWN_LABEL = RejectionCode.UNKNOWN_LABEL
BUDGET = RejectionCode.BUDGET
NOT_IMPLEMENTED = RejectionCode.NOT_IMPLEMENTED
UNKNOWN_TOKEN = RejectionCode.UNKNOWN_TOKEN
BAD_CREDENTIALS = RejectionCode.BAD_CREDENTIALS
UNKNOWN_PROJECT = RejectionCode.UNKNOWN_PROJECT
UNKNOWN_ACTOR = RejectionCode.UNKNOWN_ACTOR
ROLE_REQUIRED = RejectionCode.ROLE_REQUIRED
SCOPE_DENIED = RejectionCode.SCOPE_DENIED
CONFLICT = RejectionCode.CONFLICT
BUSY = RejectionCode.BUSY
MALFORMED_ARGUMENT = RejectionCode.MALFORMED_ARGUMENT
MALFORMED_COLUMN = RejectionCode.MALFORMED_COLUMN
INCOMPLETE_VERIFICATION = RejectionCode.INCOMPLETE_VERIFICATION
NOT_A_BOARD = RejectionCode.NOT_A_BOARD


class RejectionData(BaseModel):
    """Payload of a refusal; transports render it verbatim."""

    code: RejectionCode
    message: str
    legal: Sequence[str] | None = None
    details: Mapping[str, Any] | None = None


class Rejected(Exception):
    """Raised by services; transports turn it into a structured refusal."""

    def __init__(self, data: RejectionData) -> None:
        super().__init__(data.message)
        self.data = data


def reject(
    code: RejectionCode,
    message: str,
    *,
    legal: Sequence[str] | None = None,
    details: Mapping[str, Any] | None = None,
) -> Rejected:
    return Rejected(
        RejectionData(
            code=code,
            message=message,
            legal=list(legal) if legal is not None else None,
            details=details,
        )
    )


def refusal(exc: Rejected) -> dict:
    """The docs/06 wire shape: `{"error": {code, message, legal?, details?}}`.

    Every transport renders a refusal through this — CLI stderr, REST body, MCP
    tool result — so an agent sees one structure whichever door it came through.
    """

    return {"error": exc.data.model_dump(mode="json", exclude_none=True)}
