"""The service's door to the board (docs/09: the service never opens the board DB).

The service talks to the board only through the served jobs REST routes
(docs/06-jobs) — it is an HTTP client of the served contract, never a writer
into server tables (docs/09 one-write-path, read across the wrapper's rule).
The shape follows `worker/kabanai_worker/board.py`: a Protocol door whose
methods answer the contract's bodies, and `unwrap` turning a refusal body into
`BoardRefusal` so the service surfaces the code with its details — no silent
retry, no fallback, no false success.

`NO_JOB` is not a refusal here: docs/06-jobs names it the ordinary empty queue
(the sibling of the wrapper's `NO_TASK`), so `unwrap_claim` converts it to
`None` and the loop waits `poll_interval_s` and asks again. Every other error
body reaches `unwrap` and surfaces as a `BoardRefusal` — the conversion is
shipped here so every implementation of the protocol answers the same way (the
wrapper's `unwrap_pick` precedent, read across).

`CONFLICT` is the one refusal the cycle does not end the task over (KBN-94's
recorded reading): a result or fail post answered `CONFLICT` means the lease
died or a sibling replica landed the job first — the code is surfaced (logged
by `loop.py`) and the loop moves on; a false success is forbidden.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx


class BoardRefusal(Exception):
    """The board refused a service call; carries the named code and its details.

    Surfacing the refusal is the point: the code names what went wrong
    (`CONFLICT`, `SCOPE_DENIED`, …) and the `details` let the caller act. A
    service that swallowed this and reported a state anyway would be the false
    success docs/06-jobs forbids (the wrapper's BoardRefusal, read across).
    """

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


def unwrap(response: dict[str, Any]) -> dict[str, Any]:
    """The body a route answered, or a `BoardRefusal` naming the board's refusal.

    A success body carries its fields; a refusal body carries `error`. Anything
    else is a contract violation the service surfaces rather than guesses at.
    """

    error = response.get("error")
    if isinstance(error, dict):
        details = error.get("details")
        raise BoardRefusal(
            str(error.get("code", "")),
            str(error.get("message", "")),
            details if isinstance(details, dict) else None,
        )
    if not response:
        raise BoardRefusal("", "the board answered an empty body", None)
    return response


#: The code docs/06-jobs names for the ordinary empty queue: the answer the
#: loop waits out and asks again, never a refusal (the wrapper's `NO_TASK`,
#: read across).
NO_JOB = "NO_JOB"

#: The code docs/06-jobs names for a result/fail post on a job that is not
#: leased: the lease died, or a sibling replica landed the job first. The one
#: refusal the cycle surfaces and moves on over (KBN-94's recorded reading).
CONFLICT = "CONFLICT"


def unwrap_claim(response: dict[str, Any]) -> dict[str, Any] | None:
    """The claim body: the answer, or `None` — the ordinary empty queue.

    NO_JOB is not a refusal here: docs/06-jobs names it the answer an empty
    queue gives, so it converts to `None` and the loop waits `poll_interval_s`
    and asks again. Every other error body reaches `unwrap` and surfaces as a
    `BoardRefusal` — the conversion is shipped here so every implementation of
    the protocol answers the same way (the wrapper's `unwrap_pick` precedent).
    """

    error = response.get("error")
    if isinstance(error, dict) and str(error.get("code", "")) == NO_JOB:
        return None
    return unwrap(response)


class JobsClient(Protocol):
    """The jobs routes the service's cycle calls (docs/06-jobs).

    `claim` answers the claim body (`{job: {...}, settings: {...}}`) or `None`
    for the ordinary empty queue; `post_result` and `post_fail` land the
    translation or the error text. Each answers the route's body; `unwrap`
    turns a refusal into a `BoardRefusal`. The service never writes a server
    table directly.
    """

    async def claim(self) -> dict[str, Any] | None: ...

    async def post_result(self, job_id: str, *, title: str, description: str) -> dict[str, Any]: ...

    async def post_fail(self, job_id: str, *, error: str) -> dict[str, Any]: ...


class HttpJobsClient:
    """The production door: httpx over the board's served routes.

    `transport` is injectable so the tests drive the real routes in-process
    (`httpx.ASGITransport` over the real app — the board's answers are never
    mocked, docs/09's faithful in-process shape); production leaves it None
    and httpx answers over the network.
    """

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout_s,
            transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def claim(self) -> dict[str, Any] | None:
        response = await self._client.post("/jobs/translations/claim")
        return unwrap_claim(response.json())

    async def post_result(self, job_id: str, *, title: str, description: str) -> dict[str, Any]:
        response = await self._client.post(
            f"/jobs/translations/{job_id}/result",
            json={"title": title, "description": description},
        )
        return unwrap(response.json())

    async def post_fail(self, job_id: str, *, error: str) -> dict[str, Any]:
        response = await self._client.post(
            f"/jobs/translations/{job_id}/fail",
            json={"error": error},
        )
        return unwrap(response.json())
