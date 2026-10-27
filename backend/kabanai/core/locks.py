"""Service-layer guards that make claim/lease mutations atomic (docs/05-pickup).

SQLite gives us no portable `INSERT ... WHERE NOT EXISTS`, so the claim guard
runs as: guard-query + insert inside one transaction, under an asyncio lock
keyed by the entity being claimed. Two racing claimants are serialised in the
single server process, so exactly one observes no live lease.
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
