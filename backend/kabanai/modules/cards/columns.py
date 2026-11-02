"""The one parse of a stored JSON column, and the guard a **scan** holds (docs/03, docs/06).

docs/06 06-conventions makes `MALFORMED_COLUMN` the answer of every ask that
**consults** a column of a card row whose stored text does not parse into the
shape docs/03 declares for it: the reads (KBN-46), the two writes that consult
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
from typing import Any

from ...core.errors import MALFORMED_COLUMN, reject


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

    A **scan** of a damaged column does not answer through this function: it
    collects instead, through `ScanColumns`, so that one refusal names every row
    the scan read rather than the first one it happened to reach. A column that
    belongs to an **attempt** row answers through `parse_attempt_column` beside
    it, which owes the caller one name more.
    """

    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise reject(
            MALFORMED_COLUMN,
            f"the {column} column of this card holds text that does not parse as "
            "the JSON docs/03 declares for it",
            details={"card": card_key, "column": column},
        ) from exc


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

        `None` means "this row's column will not parse" and nothing more: the
        caller must not read it as an empty list, an empty object or a value —
        the ask that reads this scan's answer is already refused by `refuse`.
        """

        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._damaged.add((card_key, column, ""))
            return None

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
        """

        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._damaged.add((card_key, column, attempt_id))
            return None

    def refuse(self) -> None:
        """The one refusal for every damaged row this guard read, or nothing."""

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
            f"this scan read {len(pairs)} stored column{plural} whose text does not "
            f"parse as the JSON docs/03 declares for it, {where} among them",
            details={"malformed": pairs, "count": len(pairs)},
        )
