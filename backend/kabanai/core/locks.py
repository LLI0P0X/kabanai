"""Service-layer guards that make claim/lease mutations atomic (docs/05-pickup).

SQLite gives us no portable `INSERT ... WHERE NOT EXISTS`, so the claim guard
runs as: guard-query + insert inside one transaction, under an asyncio lock
keyed by the entity being claimed. Two racing claimants are serialised in the
single server process, so exactly one observes no live lease **at a time** —
this lock holds only the callers that share one process.

Across processes it cannot: separate interpreters have separate registries. What
carries the rule there is SQLite's own write lock, taken when the transaction
opens (`BEGIN IMMEDIATE`, `core.db`) rather than at its first write, with the
guard re-read inside that transaction. Both halves are load-bearing — no index
can express "at most one *live* lease per card", because a lease that died but
has not been swept still carries `status='leased'` until housekeeping flips it
(docs/09-enforcement; the cross-process proof is `tests/test_claim_race.py`).
"""

from __future__ import annotations

import asyncio
from typing import Any

_LOCKS: dict[tuple[str, str], Any] = {}


def guard(name: str, key: str) -> asyncio.Lock:
    """Lock for one claim target; the pair keys the registry."""

    identity = (name, key)
    existing = _LOCKS.get(identity)
    if existing is not None:
        return existing
    created = asyncio.Lock()
    _LOCKS[identity] = created
    return created
