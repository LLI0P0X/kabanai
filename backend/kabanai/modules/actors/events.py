"""The event types the `actors` module owns (docs/09: `events.py` per module)."""

from __future__ import annotations

MODULE = "actors"

EMITS = frozenset(
    {
        "actor.registered",
        "actor.password_set",
        "agent.status_changed",
        "member.joined",
        "token.issued",
        "token.revoked",
    }
)
