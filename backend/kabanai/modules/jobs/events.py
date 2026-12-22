"""The event types the `jobs` module owns (docs/09: `events.py` per module).

The `job.*` family was registered on the bus with owner "jobs" since the first
revision (events/types.py) while no module claimed it — "a type no module
claims is a defect" (docs/09) — and this module is the claim (KBN-93). The
four members are the queue's whole life: `job.queued` (a row landed, or a
dead lease returned one to the pool), `job.claimed`, `job.done` and
`job.failed`. The shapes are the registered ones: `{lang, src_hash}` for
queued/claimed/done, `{lang, error, attempts}` for failed.
"""

from __future__ import annotations

MODULE = "jobs"

EMITS = frozenset({"job.queued", "job.claimed", "job.done", "job.failed"})
