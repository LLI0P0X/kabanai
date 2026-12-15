"""The event types the `reviews` module owns (docs/09: `events.py` per module).

A review's fact is the event row itself: docs/03 stores reviews as
`review.done` events and keeps no reviews table in v1, so this module owns
that one type and no table, and its `service.py` writes no SQL of its own —
the routing's comments, stage move and escalation belong to the modules that
own them (docs/09's one write path).
"""

from __future__ import annotations

MODULE = "reviews"

EMITS = frozenset({"review.done"})