"""The translation service's loop (docs/09-external-work).

The cycle docs/09 names — `claim -> translate (ollama/API per project settings)
-> post result` — against the served routes (docs/06-jobs), with the fail leg
the contract carries: a provider error posts `/{id}/fail` with the error text,
and the board counts attempts and lands `failed` at `translation.max_attempts`
(the service never counts). This is a function entry (`run_service`), not a
console script — the deployment shape (`deploy/translation-service/`, the
systemd unit template) is a separate concern, and `__main__` composes the
production door over it.

The readings this module records (KBN-94's filing pictures):

* **NO_JOB is the ordinary answer.** docs/06-jobs names it the sibling of
  `NO_TASK`: the bearer's projects have nothing queued. `board.unwrap_claim`
  turns it into `None`, and the cycle waits the named `poll_interval_s` — read
  from the host config, never a literal — and asks again. Every other refusal
  surfaces as `BoardRefusal` and ends the task with it (the wrapper's
  discipline: a loop that swallowed a refusal would hide the single fact an
  operator could act on).

* **CONFLICT is surfaced and moved on over.** A result or fail post answered
  `CONFLICT` means the lease died (the sweep requeued the job) or a sibling
  replica landed it first (docs/09: stateless, N replicas). The code is
  logged with its details — never swallowed into a false success — and the
  cycle goes back to claiming. The one refusal that does not end the task.

* **The provider error lands on the board.** A `ProviderError` from the
  factory or the provider posts the fail with its text; the board charges the
  attempt. The service holds no retry count of its own.

* **The stop is cancellation.** The daemon runs until its task is cancelled
  (the unit's stop); the loop catches nothing beyond the two answers it owns —
  NO_JOB's wait and a post-leg CONFLICT's move-on.

* **The per-project settings ride the claim answer.** The provider is mapped
  from the settings the claim answer carries (docs/06-jobs, KBN-94's recorded
  reading): the board's deep-merge chain stays the single source of truth, and
  the factory is injected so the tests stand fakes over it without a real
  model call anywhere.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .board import CONFLICT, BoardRefusal, JobsClient
from .config import ServiceSettings
from .providers import ProviderError, ProviderFactory, build_provider_factory

logger = logging.getLogger(__name__)

#: The loop's pacing hook: what the cycle sleeps between polls. Production is
#: `asyncio.sleep`; a test injects a sleeper that records the durations, so no
#: test sleeps for real (the wrapper's Sleeper, read across).
Sleeper = Callable[[float], Awaitable[None]]


class LoopError(RuntimeError):
    """The loop could not start, or met a body it has no rule for.

    The failure is surfaced with what is missing, never swallowed into a false
    success. A board **refusal** is not this — it surfaces as `BoardRefusal`
    from `unwrap`, with its code and details.
    """


async def _post_fail(client: JobsClient, job_id: str, error: str) -> None:
    """The fail leg: the error text lands; the board counts (docs/06-jobs).

    A fail answered `CONFLICT` means the lease died mid-work — the job is
    already back in the pool, the fail is moot: surface the code and move on,
    never a false success and never a silent retry.
    """

    try:
        await client.post_fail(job_id, error=error)
    except BoardRefusal as refusal:
        if refusal.code == CONFLICT:
            logger.warning(
                "job %s: the fail post was refused %s — the lease died mid-work; "
                "surfaced and moved on",
                job_id,
                refusal.code,
            )
            return
        raise


async def _work(client: JobsClient, factory: ProviderFactory, body: Mapping[str, Any]) -> None:
    """One claimed job: translate, then land the result or the error.

    The claim answer carries the job and the project's resolved translation
    settings; the factory maps the settings onto the provider (the recorded
    reading — the board is the single source of truth). A provider error posts
    the fail with the text; a result post answered `CONFLICT` is surfaced and
    moved on over (the lease died or a sibling landed it); any other refusal
    ends the task with it.
    """

    job = body.get("job")
    claimed_settings = body.get("settings")
    if not isinstance(job, Mapping) or not isinstance(claimed_settings, Mapping):
        raise LoopError(
            "the claim answered no job/settings — the served contract (docs/06-jobs) "
            "names both, and a claim without them is a contract violation the "
            "service surfaces rather than guesses at"
        )
    job_id = str(job["id"])
    lang = str(job["lang"])
    source = job["source"]
    try:
        provider = factory(claimed_settings)
        result = await provider.translate(
            title=str(source["title"]),
            description=str(source["description"]),
            lang=lang,
        )
    except ProviderError as exc:
        await _post_fail(client, job_id, str(exc))
        return
    try:
        await client.post_result(job_id, title=result.title, description=result.description)
    except BoardRefusal as refusal:
        if refusal.code == CONFLICT:
            logger.warning(
                "job %s: the result post was refused %s — the lease died or a sibling "
                "replica landed it; surfaced and moved on, never a false success",
                job_id,
                refusal.code,
            )
            return
        raise


async def run_service(
    client: JobsClient,
    settings: ServiceSettings,
    *,
    provider_factory: ProviderFactory | None = None,
    sleeper: Sleeper = asyncio.sleep,
) -> None:
    """The daemon's cycle (docs/09-external-work): claim, translate, post, repeat.

    The loop runs until its task is cancelled: it catches nothing beyond the
    two answers it owns — `NO_JOB` (wait `settings.poll_interval_s` and ask
    again) and a post-leg `CONFLICT` (surface and move on). The provider
    factory is injected like the loop's other externals; a composition that
    supplies none gets the real factory paced by the service config.
    """

    factory = (
        provider_factory if provider_factory is not None else build_provider_factory(settings)
    )
    while True:
        body = await client.claim()
        if body is None:
            # The ordinary empty queue: wait the named poll interval and ask again.
            await sleeper(settings.poll_interval_s)
            continue
        await _work(client, factory, body)
