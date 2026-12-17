"""The runner wrapper's heartbeat duty (docs/05-runner duty 6).

The wrapper touches the lease at least every `worker.heartbeat_min` even when
the agent makes no MCP calls — with the wrapper, a quiet session is renewed
behind nobody's back, because the wrapper is the process that started it. The
interval is the host-side mirror of the board's `worker.heartbeat_min` (KBN-76
open point 2's reading, recorded again by KBN-77 open point 2: the wrapper does
not import the server package, so the host declares its own copy in
`config.WorkerSettings` and the duty reads it here).

The periodic driving is the runner loop's (owed and unscheduled; KBN-78 open
point 2 records it): this module owes the touch itself and the interval's first
reader, and the loop paces them — a renew function the loop drives, not a loop
of its own (KBN-77 open point 7).

A refusal is a refusal (CLAUDE.md): `unwrap` turns the board's `STALE_LEASE` —
a lease that died is never silently renewed — or `NOT_LEASE_HOLDER` into a
`BoardRefusal` that surfaces with its code and details.
"""

from __future__ import annotations

from typing import Any

from .board import BoardClient, unwrap
from .config import WorkerSettings

#: Unit conversion: the interval is named in minutes (docs/05 duty 6), the loop
#: paces in seconds — the same named-conversion form `core.dtime` uses.
SECONDS_PER_MINUTE = 60


async def renew_lease(board: BoardClient, attempt_id: str) -> dict[str, Any]:
    """One touch of the lease: the board's `heartbeat` verb (docs/06).

    The body answers `heartbeat_at` and the renewed `lease_expires_at` — the
    stamp moved to now plus the project's agent TTL. A dead lease answers
    `STALE_LEASE` and another producer's answers `NOT_LEASE_HOLDER`; both
    surface as `BoardRefusal`, never a silent renewal.
    """

    return unwrap(await board.heartbeat(attempt_id=attempt_id))


def heartbeat_interval_s(settings: WorkerSettings) -> int:
    """The interval between touches, in seconds — the host mirror of the
    board's `worker.heartbeat_min` (default 10), and the wrapper's first reader
    of the heartbeat interval (KBN-77): the runner loop (owed and unscheduled;
    KBN-78 open point 2 records it) paces `renew_lease` by what this answers.
    """

    return settings.heartbeat_min * SECONDS_PER_MINUTE