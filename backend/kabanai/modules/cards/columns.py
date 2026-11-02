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

It lives in a module of its own rather than in `service.py` because
`repo.distinct_labels` reads a JSON column too, and `repo` may not import the
service that imports it (docs/09: `repo.py` owns the SQL, the service owns the
rules, and neither reaches past the other). The service re-exports
`parse_column`, so a caller that reached it through `cards.service` — the
compact `card show` projection in `cli.py` — keeps reaching the same one.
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
    the scan read rather than the first one it happened to reach.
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
    """

    def __init__(self) -> None:
        self._damaged: set[tuple[str, str]] = set()

    def parse(self, column: str, text: Any, *, card_key: str) -> Any | None:
        """The same JSON parse, with damage recorded instead of raised.

        `None` means "this row's column will not parse" and nothing more: the
        caller must not read it as an empty list, an empty object or a value —
        the ask that reads this scan's answer is already refused by `refuse`.
        """

        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._damaged.add((card_key, column))
            return None

    def refuse(self) -> None:
        """The one refusal for every damaged row this guard read, or nothing."""

        if not self._damaged:
            return
        pairs = [{"card": key, "column": column} for key, column in sorted(self._damaged)]
        first = pairs[0]
        plural = "" if len(pairs) == 1 else "s"
        raise reject(
            MALFORMED_COLUMN,
            f"this scan read {len(pairs)} card column{plural} whose stored text does "
            f"not parse as the JSON docs/03 declares for it, {first['column']} of "
            f"{first['card']} among them",
            details={"malformed": pairs, "count": len(pairs)},
        )
