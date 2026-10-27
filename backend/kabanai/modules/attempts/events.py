"""The event types the `attempts` module owns (docs/09: `events.py` per module).

`lease.touched` lives here because a lease is a live attempt row (docs/05-leases)
— refreshing one is this module's act, not the transport's.
"""

from __future__ import annotations

MODULE = "attempts"

EMITS = frozenset(
    {
        "attempt.started",
        "attempt.completed",
        "attempt.debriefed",
        "attempt.expired",
        "attempt.released",
        "lease.touched",
    }
)
