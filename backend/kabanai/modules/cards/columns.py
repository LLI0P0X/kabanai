"""The one parse of a stored JSON column, and the guard a **scan** holds (docs/03, docs/06).

docs/06 06-conventions makes `MALFORMED_COLUMN` the answer of every ask that
**consults** a column of a card row which does not hold the JSON shape docs/03
declares for it: **text that will not parse, or text that parses into the wrong
kind**. That second half joined on 2026-11-02 (KBN-56), and `COLUMN_SHAPES`
below is where the shape a guarded column must hold is declared, once. The asks
are the ones docs/06 names: the reads (KBN-46), the two writes that consult
one card's column before deciding (KBN-49), and since 2026-11-01 the **scans**
that consult one column once per row over a set of rows — the queue through
`cards.service.pickable`, and a filtered `list_cards` / `card list` (KBN-50);
widened on 2026-11-02 (KBN-59) to a third scan, the `infra-fix` lookup the
`post_debrief` `env` routing runs over `attempts.service`, which **propagates**
the refusal to the verb that made the lookup instead of swallowing it at the
routing. One parse, one code, so the same damaged row cannot mean two different
things depending on which ask happened to reach it.

The same day (KBN-60) the set reached past the `cards` table for the first
time, and this module is where that landed rather than a parse of
`attempts.verification_results` copied into a service: the debrief **history**
(`attempts.service.history`, which is what `get_attempts`, `attempt history`
and `GET /cards/{key}/attempts` all read) consults that column once per attempt
row and answers as a **scan**, and the **`review_queue` entry gate** in
`cards.service.move_stage` consults exactly one attempt row and answers as a
**consult**. Membership follows which *column* an ask reads; which table the row
sits in decides only what the refusal has to *name*, and that is why this module
carries two entry points per shape instead of one. A card column's pair stays
`{card, column}` — every ask above and the tests that pinned them are unchanged.
An attempt column adds the **`attempt`** whose text is damaged, because the
damaged row is not the row the caller pointed at and `attempts` is where this
board's rows multiply: `details` carry `card`, `column` **and** `attempt` there
(docs/06 06-conventions).

The 2026-11-02 widening of the *trigger* (KBN-56) moved no ask and changed no
`details`, because it lives here and nowhere else: a stored `flags` holding
`[]`, a `labels` holding `{}` and a `labels` array holding a number are as
unreadable to those asks as text that will not parse, so they answer the same
code with the same pair, and only the sentence differs — a consult names the
kind it found, and a scan keeps one sentence naming both halves at once. The
declaration is `COLUMN_SHAPES`, applied by `parse_column` and by
`ScanColumns.parse`; every ask docs/06 names already reaches the damage through
one of those two entry points, which is why the widening lands on all of them
at once and why no service, transport or repo holds a kind test of its own
(docs/06 06-conventions). A column absent from the table is not this guard's
business: the four *list* columns keep KBN-46's write guard
(`cards.service.require_list_shape`) and, for the three the payload renders,
KBN-46's read guard (`cards.service._list_column`), and the two attempt entry
points keep the parse half alone — a wrong-kind `attempts.verification_results`
is recorded open in docs/06 rather than built here. `i18n` joined the table at
KBN-82: the board projection became the first ask to consult the column's kind,
and docs/06 06-conventions makes every consulting ask refuse the wrong kind.

It lives in a module of its own rather than in `service.py` because
`repo.distinct_labels` reads a JSON column too, and `repo` may not import the
service that imports it (docs/09: `repo.py` owns the SQL, the service owns the
rules, and neither reaches past the other). The service re-exports
`parse_column`, so a caller that reached it through `cards.service` — the
compact `card show` projection in `cli.py` — keeps reaching the same one. The
direction still decides after KBN-60: `attempts.service` imports this module (it
already did for the claim's `flags` consult and for the `infra-fix` lookup), and
the `review_queue` gate consults an attempt row through the same import, so
neither service reaches into the other for a parse. This module imports
`core.errors` and nothing else.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from ...core.errors import MALFORMED_COLUMN, reject


def kind_word(value: Any) -> str:
    """The JSON kind a value actually has, in the words a refusal names it with.

    `bool` is tested before the numbers on purpose: in Python it is a subclass
    of `int`, while to a caller who stored `true` in a column it is a boolean
    and nothing else, and a refusal calling it a number would send them to the
    wrong hole in the row.

    Public since 2026-11-02 (KBN-63), and public for one reason: the words a
    **write** refusal needs are the words a read refusal already had. The
    `complete_attempt` guard names the kind an argument arrived as
    (`MALFORMED_ARGUMENT`, docs/06 06-conventions' fourth service case), and a
    second spelling of *an array* / *a number* / *null* somewhere else is a
    second vocabulary for one fact. This module still imports `core.errors` and
    nothing else, and the write side imports the word rather than the refusal.
    """

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list):
        return "an array"
    return "an object"


def _holds_object(value: Any) -> str | None:
    """`None` for the object docs/03 declares for `flags`; else the kind found."""

    return None if isinstance(value, dict) else kind_word(value)


def _holds_string_array(value: Any) -> str | None:
    """`None` for the array of strings docs/03 declares for `labels`.

    An array holding the wrong *items* names its items, because that is the
    fact a caller can act on: `["spike", 7]` is an array, and what is broken
    inside it is a number.
    """

    if not isinstance(value, list):
        return kind_word(value)
    for item in value:
        if not isinstance(item, str):
            return f"an array holding {kind_word(item)}"
    return None


def _holds_lang_map(value: Any) -> str | None:
    """`None` for the `{lang: {...}}` object docs/03 declares for `i18n`; else the kind found.

    The nested half names the language whose entry is not an object, the way
    `_holds_string_array` names its items: `{"ru": 7}` is an object, and what
    is broken inside it is the entry for `ru`. The entry's own keys are not
    checked here — docs/03 names them, but no reader of this build indexes
    them positionally: the board badge (KBN-82) reads them with `.get`, and a
    missing `src_hash` answers "not verifiably up-to-date" rather than a crash.
    """

    if not isinstance(value, dict):
        return kind_word(value)
    for lang, entry in value.items():
        if not isinstance(entry, dict):
            return f"an object holding {kind_word(entry)} for {lang}"
    return None


#: The JSON shape docs/03 declares for the three `cards` columns this module
#: parses — declared once, in this one table, and consulted by `parse_column`
#: and `ScanColumns.parse` and by nothing else (docs/06 06-conventions, KBN-56).
#: A column absent from it is not this guard's business: the four *list* columns
#: keep the write guard `cards.service.require_list_shape` and, for the three
#: the payload renders, the read guard `cards.service._list_column`, both from
#: KBN-46; `i18n` joined the table at KBN-82, when the board projection became
#: the first ask to consult its kind (docs/06 06-conventions makes every
#: consulting ask refuse the wrong kind, and the board badge reads the column
#: once per row); and no `attempts` column is declared, which is what leaves a
#: wrong-kind `verification_results` the open question docs/06 records rather
#: than an answer given here.
#:
#: `expected` is the wording docs/03's own DDL comment uses for that column, so
#: the sentence a refusal prints names a shape the caller can go and read. The
#: checker answers `None` when the value holds that shape, and otherwise the
#: words for the kind it found: "parses to an array" has to be sayable, or a
#: caller told only that a column is unreadable re-types the same text and
#: learns nothing.
COLUMN_SHAPES: Mapping[str, tuple[str, Callable[[Any], str | None]]] = {
    "flags": ("object", _holds_object),
    "i18n": ("object", _holds_lang_map),
    "labels": ("array of strings", _holds_string_array),
}


def _wrong_kind(column: str, parsed: Any) -> tuple[str, str] | None:
    """`(the kind found, the shape declared)` when a declared column parsed into
    a kind docs/03 does not give it; `None` when it holds its shape.

    The second kind of `None` is the load-bearing one: a column this table does
    not name answers `None` and is left to the guard that does own it, so
    widening this set cannot quietly re-shape a column another card settled.
    """

    shape = COLUMN_SHAPES.get(column)
    if shape is None:
        return None
    found = shape[1](parsed)
    return None if found is None else (found, shape[0])


def parse_column(column: str, text: Any, *, card_key: str) -> Any:
    """A JSON column stored as text (docs/03), parsed on the way out.

    The read path keeps parsing what it is handed — this is that parse, and the
    only one — but stored text that will not parse is refused by name: docs/06
    `MALFORMED_COLUMN` (06-conventions, KBN-46). The two other answers are closed
    to this board: a traceback out of a service, and the same ask answered with
    the column quietly left out (an omitted `VERIFICATION` would show an agent a
    card with no declared gate, which is the column the `review_queue` entry gate
    reads, docs/02). `details` carry the `card` and the `column` — the pair the
    caller repairs with a replacement `update_card` carrying well-formed text,
    since a replacement writes no reading of the value it overwrites.

    A column of the one shape this module declares (`COLUMN_SHAPES`) is refused
    by the same code, the same `details` and a different sentence when its text
    parses cleanly into another kind (docs/06 06-conventions, KBN-56): the
    sentence names the kind it found. That is the same unreadable fact one step
    later, and the asks prove it — `flag_card` has no flag map to update out of
    an array, a queue pick has no `needs_human` to read out of one, and the
    `done` gate would answer *not a spike* about labels it never read. A column
    this table does not name keeps the answer it already had.

    A **scan** of a damaged column does not answer through this function: it
    collects instead, through `ScanColumns`, so that one refusal names every row
    the scan read rather than the first one it happened to reach. A column that
    belongs to an **attempt** row answers through `parse_attempt_column` beside
    it, which owes the caller one name more.
    """

    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise reject(
            MALFORMED_COLUMN,
            f"the {column} column of this card holds text that does not parse as "
            "the JSON docs/03 declares for it",
            details={"card": card_key, "column": column},
        ) from exc
    wrong = _wrong_kind(column, parsed)
    if wrong is not None:
        found, expected = wrong
        raise reject(
            MALFORMED_COLUMN,
            f"the {column} column of this card parses to {found}, which is not the "
            f"JSON {expected} docs/03 declares for it",
            details={"card": card_key, "column": column},
        )
    return parsed


def parse_attempt_column(
    column: str, text: Any, *, card_key: str, attempt_id: str
) -> Any:
    """The same parse and the same code for a column of an **attempt** row (KBN-60).

    One fact, one refusal: stored text that will not parse into the JSON docs/03
    declares for it is unreadable whether the row sits in `cards` or in
    `attempts`, so no new code name joins the set (docs/06 06-conventions). What
    differs is what the refusal must name. `details` carry the `card` the caller
    typed *and* the `attempt` the damage sits in, and docs/06 records the two
    alternatives it weighed and refused: naming only the card names no row
    anyone can locate in a table where one card owns as many attempts as its
    budget allows, and naming only the attempt carries an id the caller never
    typed and cannot act on — the rule this doc holds everywhere else
    (`ALREADY_CLAIMED` names a name, a `blocked_by` refusal names blockers by
    card key).

    This is a **consult** of exactly one attempt row: today the `review_queue`
    entry gate, which reads its card's latest attempt and refuses the move with
    nothing written. A scan collects through `ScanColumns.parse_attempt`.

    The trigger's other half (KBN-56) deliberately stops at the `cards` table: no
    `attempts` column is declared in `COLUMN_SHAPES`, and docs/06 records a
    wrong-kind `verification_results` as an open question rather than as an
    answer this build gives. So an object stored in that column still parses,
    still echoes back to the caller as the object it is, and is refused by
    nothing — and leaving that behavior exactly as it was is what lets a later
    card decide the question instead of inheriting a refusal nobody designed.
    """

    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise reject(
            MALFORMED_COLUMN,
            f"the {column} column of attempt {attempt_id} holds text that does not "
            "parse as the JSON docs/03 declares for it",
            details={"card": card_key, "column": column, "attempt": attempt_id},
        ) from exc


class ScanColumns:
    """What a scan holds instead of refusing one row at a time (docs/06, KBN-50).

    A scan that consults a JSON column per row answers `MALFORMED_COLUMN` **as a
    whole**: one unreadable row refuses the entire ask, no partial answer hands
    back the readable rows beside a list of the ones left out, and no new code
    name was needed for the job (06-conventions). What it owes the caller in
    exchange is completeness — one refusal naming **every** damaged row its read
    touched — because a damaged `flags` column has no door-side repair (KBN-49):
    whoever holds the file fixes it by hand, and nobody holding a file belongs in
    a retry loop that uncovers one damaged row per call.

    So a scan parses through `parse`, which records damage and returns `None`
    for it, and calls `refuse` once its read is done — after every consult,
    before any `limit` cut, and before any refusal that would need the unreadable
    rows to answer it (the `UNKNOWN_LABEL` refusal whose `known` list is built out
    of exactly those rows). A guard that read nothing damaged refuses nothing:
    `refuse` on a clean scan is a no-op, never a success claim of its own.

    Damage is damage whichever half of the trigger found it (KBN-56): a column
    that parsed into a kind docs/03 does not give it lands in the same set and
    is named in the same pair-list, because what a scan owes its caller is
    completeness about *rows*, not a taxonomy of why each row is unreadable —
    `details` stay `{card, column}` either way, and one sentence names both
    halves.

    The guard covers both row families, since the damage and the order are the
    same fact wherever the column sits: `parse` collects a column of a **card**
    row, `parse_attempt` collects a column of an **attempt** row and carries the
    third name with it. `refuse` answers one refusal for the whole scan either
    way, and `details` name every damaged row it read — a card pair keeping the
    two names it has always carried, an attempt pair adding the `attempt` whose
    text is damaged (docs/06 06-conventions, KBN-60). A scan that reached no
    attempt row answers exactly the pair-list it did before this widening.
    """

    def __init__(self) -> None:
        # `(card, column, attempt)`; the empty string is a card row, which has no
        # attempt to name, and it sorts first so the card pairs keep their order.
        self._damaged: set[tuple[str, str, str]] = set()

    def parse(self, column: str, text: Any, *, card_key: str) -> Any | None:
        """The same JSON parse, with damage recorded instead of raised.

        `None` means "this row's column will not parse, or parsed into a kind
        docs/03 does not declare for it" (docs/06 06-conventions, KBN-56) and
        nothing more: the caller must not read it as an empty list, an empty
        object or a value — the ask that reads this scan's answer is already
        refused by `refuse`.
        """

        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._damaged.add((card_key, column, ""))
            return None
        if _wrong_kind(column, parsed) is not None:
            self._damaged.add((card_key, column, ""))
            return None
        return parsed

    def parse_attempt(
        self, column: str, text: Any, *, card_key: str, attempt_id: str
    ) -> Any | None:
        """The same collect, for a column stored on an **attempt** row (KBN-60).

        The card the caller named and the attempt the damage sits in are both
        recorded, because a history scan reads one card's rows and a refusal that
        stopped at the card would leave the caller to guess which of that card's
        attempts to look at — while the rows this scan refuses *are* the rows that
        door normally hands over with an id on each. `card_key` is the card whose
        history was read: a scan reads that card's rows and nobody else's, so it
        never names a row of another card.

        Like `parse_attempt_column` beside it, this collect stays on the parse
        half of the trigger (KBN-56): no `attempts` column is declared in
        `COLUMN_SHAPES`, so nothing here collects a wrong-kind report, and docs/06
        keeps that question open rather than answered.
        """

        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._damaged.add((card_key, column, attempt_id))
            return None

    def refuse(self) -> None:
        """The one refusal for every damaged row this guard read, or nothing.

        One sentence covers both halves of the trigger (KBN-56), because the
        guard records one fact per row — *this row's column is unreadable* — and
        a caller holding every damaged row does not need to be told which half
        made each one unreadable to know which rows to re-type.
        """

        if not self._damaged:
            return
        pairs: list[dict[str, str]] = []
        for card_key, column, attempt_id in sorted(self._damaged):
            pair = {"card": card_key, "column": column}
            if attempt_id:
                pair["attempt"] = attempt_id
            pairs.append(pair)
        first = pairs[0]
        plural = "" if len(pairs) == 1 else "s"
        where = f"{first['column']} of {first['card']}"
        if "attempt" in first:
            where = f"{first['column']} of attempt {first['attempt']} of {first['card']}"
        raise reject(
            MALFORMED_COLUMN,
            f"this scan read {len(pairs)} stored column{plural} that do not hold the "
            "JSON shape docs/03 declares for them — text that will not parse, or "
            f"text that parses into the wrong kind — {where} among them",
            details={"malformed": pairs, "count": len(pairs)},
        )
