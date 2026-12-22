"""The service's entry point: `python -m kabanai_translation` (docs/09 deploy).

The composition the deployment artifact (`deploy/translation-service/`, the
systemd unit template) runs: the host config loads, the board door is built
over it, and the loop runs until the unit stops it. A config that names no
board door is refused loudly — a service pointing nowhere is the silent
fallback the contract forbids, so the refusal is the host's to fix (the
wrapper's BoardSettings precedent, read across).
"""

from __future__ import annotations

import asyncio

from .board import HttpJobsClient
from .config import load_settings
from .loop import LoopError, run_service


def main() -> None:
    settings = load_settings()
    if not settings.board.base_url or not settings.board.token:
        raise LoopError(
            "the service config names no board door (board.base_url / board.token); "
            "a service pointing nowhere is the silent fallback the contract forbids"
        )
    client = HttpJobsClient(
        base_url=settings.board.base_url,
        token=settings.board.token,
        timeout_s=settings.request_timeout_s,
    )
    asyncio.run(run_service(client, settings))


if __name__ == "__main__":
    main()
