"""The event types the `cards` module owns (docs/09: `events.py` per module).

Reviews are not this module's: `review.done` is owned by `reviews` (M2), so the
cards module cannot emit it even though it reads the board's review state.
"""

from __future__ import annotations

MODULE = "cards"

EMITS = frozenset(
    {
        "card.created",
        "card.updated",
        "card.moved",
        "card.flagged",
        "card.escalated",
        "card.linked",
        "card.unlinked",
        "comment.added",
    }
)
