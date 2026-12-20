"""The event types the `skills` module owns (docs/09: `events.py` per module).

The library's writes are the events: a create is `skill.added`, a content
update is `skill.updated` (docs/03 names the `skill.*` family; the member
joined the registry with the card that built the module, KBN-87). Both carry
`{name, version}` — the fact a write lands is the version the row now holds —
and both are project-scoped like every registered type (docs/03-notes).
"""

from __future__ import annotations

MODULE = "skills"

EMITS = frozenset({"skill.added", "skill.updated"})