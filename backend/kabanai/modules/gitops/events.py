"""The event types the `gitops` module owns (docs/09: `events.py` per module).

Only reports ever land here (docs/07, task.md §1): the module records branch
state as reported and emits the audit rows for it — it runs no git.
"""

from __future__ import annotations

MODULE = "gitops"

EMITS = frozenset({"branch.linked", "branch.reported"})
