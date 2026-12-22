"""The translation service, walked against the served routes (docs/06-jobs, KBN-94).

One test per acceptance leg, each walking the real doors: the CLI for the
board-side walk, the served REST routes for the consumer's door (httpx
ASGITransport over the real app — the board's answers are never mocked, the
faithful in-process shape the filing names), and FAKE providers for the
translation — a real model call never happens anywhere in the suite. The
end-to-end walk (acceptance 1) is the KBN-93 walk's last leg from the
service's side: refinement edit enqueues (mode on via env) -> the loop claims
-> fake-translates -> posts the result -> `cards.i18n` lands -> the badge goes
fresh through the board route.

The settings these tests move are env overrides of the named keys
(`translation.mode`, `translation.max_attempts`, `lease.agent_ttl_min`,
`housekeeping.tick_s`) — the same chain tests/test_translation_queue.py
drives — and the service's own constants are named keys of its closed config
model, never literals. The loop is driven until its walk's expected fact
lands: the injected sleeper raises the drive's sentinel once the expected
`NO_JOB` sequence has been observed, and the wrapper's deadline guard keeps a
loop that never reaches it from hanging the suite.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from kabanai.core import dtime
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.main import create_app, housekeeping
from kabanai.modules.cards.service import find_card
from kabanai.modules.jobs.repo import for_card
from kabanai_translation.__main__ import main as service_main
from kabanai_translation.board import HttpJobsClient
from kabanai_translation.config import BoardSettings, ServiceSettings, load_settings
from kabanai_translation.loop import LoopError, run_service
from kabanai_translation.providers import (
    ApiProvider,
    OllamaProvider,
    ProviderError,
    TranslationResult,
    provider_for,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The settings keys these tests move, all named keys rather than numbers a
#: service invented: translation on, the attempt cap the fail leg walks to,
#: the job lease window one minute (the shortest the expiry leg can age
#: past), and the housekeeping tick non-positive — docs/09's documented hook
#: (sweep once, then stop). The same shapes tests/test_translation_queue.py
#: drives.
MODE_ON = {"KABANAI_TRANSLATION__MODE": "api"}
MAX_ATTEMPTS_TWO = {"KABANAI_TRANSLATION__MAX_ATTEMPTS": "2"}
LEASE_WINDOW = {
    "KABANAI_LEASE__AGENT_TTL_MIN": "1",
    "KABANAI_HOUSEKEEPING__TICK_S": "0",
}

#: The drive's deadline — a test-harness guard, not an operational constant:
#: the loop is driven until the walk's expected fact lands, and a loop that
#: never reaches it fails the test rather than hanging the suite (the
#: wrapper's `_DEADLINE_S`, read across).
_DEADLINE_S = 30


class WalkDone(Exception):
    """The test's cue to end the drive.

    Raised from the injected sleeper once the walk's expected `NO_JOB`
    sequence has been observed — the loop catches nothing (docs/09), so the
    sentinel ends the drive the way a cancelled daemon task would (the
    wrapper's picture 8, read across).
    """


class RecordingSleeper:
    """Records every wait and raises WalkDone once `raise_after` have happened.

    No test sleeps for real (the wrapper's picture 4): the recorded durations
    are the proof the loop waited the named `poll_interval_s` — read from the
    host config, never a literal.
    """

    def __init__(self, *, raise_after: int) -> None:
        self.calls: list[float] = []
        self._raise_after = raise_after

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        if len(self.calls) >= self._raise_after:
            raise WalkDone


class FakeProvider:
    """The injected fake: deterministic lang-tagged source, so the tests
    assert the landed `cards.i18n` entry exactly (the filing's picture 6)."""

    def __init__(self, *, hook: Callable[[str], Any] | None = None) -> None:
        self.calls: list[str] = []
        self._hook = hook

    async def translate(self, *, title: str, description: str, lang: str) -> TranslationResult:
        self.calls.append(lang)
        if self._hook is not None:
            await self._hook(lang)
        return TranslationResult(title=f"{lang}:{title}", description=f"{lang}:{description}")


class ErrorProvider:
    """The injected provider error: every translate fails, walking the fail
    leg to the cap (the acceptance's proof shape)."""

    def __init__(self) -> None:
        self.calls = 0

    async def translate(self, *, title: str, description: str, lang: str) -> TranslationResult:
        self.calls += 1
        raise ProviderError("the provider is unreachable")


class RecordingFactory:
    """The injected provider factory: records the claim answer's settings it
    was handed (the proof the loop maps the provider from the claim's
    settings — KBN-94's recorded reading (a)) and answers the one fake."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self.seen: list[dict[str, Any]] = []

    def __call__(self, claim_settings: Any) -> Any:
        self.seen.append(dict(claim_settings))
        return self.provider


# --------------------------------------------------------------------------
# The doors the walks use
# --------------------------------------------------------------------------


def served_app() -> Any:
    """A real app instance of its own (the `tests/test_translation_queue.py`
    pattern: a test that needs its own server calls `create_app()`)."""

    application, _door = create_app()
    return application


def _settings(*, poll_interval_s: int = 7, token: str = "") -> ServiceSettings:
    """The service's config for a walk: the poll interval a named key, the
    door the test mints. The client's timeout reads the named key, never a
    literal."""

    return ServiceSettings(
        board=BoardSettings(base_url="http://board.test", token=token),
        poll_interval_s=poll_interval_s,
    )


def _client(app: Any, settings: ServiceSettings) -> HttpJobsClient:
    """The service's door over the REAL routes in-process: httpx
    ASGITransport over the real app — the board's answers are never mocked."""

    return HttpJobsClient(
        base_url=settings.board.base_url,
        token=settings.board.token,
        timeout_s=settings.request_timeout_s,
        transport=httpx.ASGITransport(app=app),
    )


async def _drive(coro: Any) -> None:
    """Drive the loop until the walk's sentinel lands, with the deadline
    guard: a loop that dies before it fails the drive with its own failure,
    and a loop that never reaches it fails with the deadline rather than
    hanging the suite."""

    with contextlib.suppress(WalkDone):
        await asyncio.wait_for(coro, timeout=_DEADLINE_S)


def _walk(call: Any, steps: list[list[str]]) -> None:
    for argv in steps:
        code, _body, err = call(argv)
        assert code == 0, f"the board refused a legal step: {err}"


def _project(call: Any, *, lang: str = "de") -> None:
    """A project whose owner reads the language the queue will enqueue for."""

    _walk(
        call,
        [["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox", "--lang", lang]],
    )


#: The move into the stage the enqueue rule reads, shared by the walks.
_TO_REFINEMENT = [
    "card", "move", "KBN-1", "--to", "refinement",
    "--actor", "llipox", "--reason", "walk",
]


def _refinement_card(
    call: Any, *, title: str = "a card to translate", description: str = ""
) -> None:
    _walk(
        call,
        [
            [
                "card", "add", "--project", "kaban", "--actor", "llipox",
                "--title", title, "--description", description,
            ],
            _TO_REFINEMENT,
        ],
    )


def _edit(call: Any, title: str) -> None:
    code, _body, err = call(["card", "update", "KBN-1", "--actor", "llipox", "--title", title])
    assert code == 0, f"the board refused the edit: {err}"


def _jobs_token(call: Any, *, project: str = "kaban", actor: str = "llipox") -> str:
    code, body, err = call(
        ["token", "issue", "--project", project, "--actor", actor, "--scope", "jobs:translate"]
    )
    assert code == 0, f"the board refused to mint a jobs token: {err}"
    return str(body["token"])


def _board_token(call: Any, *, project: str = "kaban", actor: str = "llipox") -> str:
    code, body, err = call(["token", "issue", "--project", project, "--actor", actor])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


async def _jobs(card_ref: str) -> list[Any]:
    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        return await for_card(conn, card_id=card.id)


async def _card_row(card_ref: str) -> Any:
    async with readonly() as conn:
        return await find_card(conn, card_ref)


async def _events(card_ref: str, *types: str) -> list[tuple[str, dict[str, Any]]]:
    async with readonly() as conn:
        card = await find_card(conn, card_ref)
        rows = await feed(conn, card_id=card.id, type_in=set(types) if types else None)
        return [(row.type, row.payload) for row in rows]


async def _board_rows(app: Any, token: str) -> list[dict[str, Any]]:
    """The board page's read, through the real route (docs/08 Board)."""

    async with httpx.AsyncClient(
        base_url="http://board.test", transport=httpx.ASGITransport(app=app)
    ) as client:
        response = await client.get(
            "/projects/kaban/cards", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        return response.json()


# --------------------------------------------------------------------------
# Acceptance 1: the-loop-runs-against-the-board (the end-to-end walk)
# --------------------------------------------------------------------------


def test_the_walk_claims_translates_lands_the_result_and_the_badge_goes_fresh(
    monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    """The KBN-93 walk's last leg from the service's side: a refinement edit
    enqueues (mode on via env), the loop claims, the fake provider translates
    deterministically, the result posts through the served route, `cards.i18n`
    lands, and the badge goes fresh through the board route. The claim answer
    carries the project's resolved settings — the recorded reading (a): the
    loop maps the provider from them, no host-side mirror. NO_JOB is the
    ordinary answer: the loop waits the named poll interval and asks again —
    two waits observed, the second claim proving the re-ask.

    The drive runs under one `asyncio.run` (the loop and its httpx door share
    one event loop); the board reads back with their own, the shape
    tests/test_translation_queue.py keeps."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call, title="a card to translate", description="the source description")
    _edit(call, "the text to translate")
    jobs_token = _jobs_token(call)
    board_token = _board_token(call)

    app = served_app()
    settings = _settings(poll_interval_s=7, token=jobs_token)
    client = _client(app, settings)
    provider = FakeProvider()
    factory = RecordingFactory(provider)
    sleeper = RecordingSleeper(raise_after=2)

    asyncio.run(_drive(run_service(client, settings, provider_factory=factory, sleeper=sleeper)))

    # The claim answer carried the project's resolved settings (reading (a)).
    assert factory.seen == [{"mode": "api", "model": None, "endpoint": None}], (
        "the loop maps the provider from the claim's settings, not a host mirror"
    )
    assert provider.calls == ["de"], "one job, one translate"

    # The deterministic fake landed exactly.
    rows = asyncio.run(_jobs("KBN-1"))
    assert len(rows) == 1 and rows[0].status == "done"
    card = asyncio.run(_card_row("KBN-1"))
    i18n = json.loads(card.i18n)
    assert i18n["de"]["title"] == "de:the text to translate"
    assert i18n["de"]["description"] == "de:the source description"

    # The badge goes fresh through the board route (docs/08: the user's language).
    board_rows = asyncio.run(_board_rows(app, board_token))
    row = next(row for row in board_rows if row["key"] == "KBN-1")
    assert row["translation"] == {"stale": False, "title": "de:the text to translate"}

    # NO_JOB waited and asked again: two waits at the named interval.
    assert sleeper.calls == [7, 7], "the loop waited poll_interval_s and re-asked"


def test_no_job_waits_the_named_interval_and_asks_again(
    monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    """The empty queue from the start: `NO_JOB` is the ordinary answer (docs/06-jobs),
    the loop waits the configured `poll_interval_s` — read from the host config,
    never a literal (two walks, two values, the wrapper's backoff proof shape) —
    and asks again. The second `NO_JOB` only happens if the loop re-claimed
    after the first wait."""

    for name, value in MODE_ON.items():
        monkeypatch.setenv(name, value)
    _project(call)  # A project, no cards: the queue is empty from the start.
    jobs_token = _jobs_token(call)
    app = served_app()

    for interval in (7, 13):
        settings = _settings(poll_interval_s=interval, token=jobs_token)
        client = _client(app, settings)
        sleeper = RecordingSleeper(raise_after=2)
        asyncio.run(_drive(run_service(client, settings, sleeper=sleeper)))
        assert sleeper.calls == [interval, interval], (
            f"the loop waited the configured {interval}s and asked again, not a literal"
        )


# --------------------------------------------------------------------------
# Acceptance 2: providers-are-config (the mapping, on fakes and canned transports)
# --------------------------------------------------------------------------


def test_the_mode_maps_to_its_provider_and_no_real_call_happens() -> None:
    """`translation.mode` api maps to the API provider, local to the ollama
    provider; a mode the mapping does not name (`off`, unknown, absent) is
    refused with a named error — never a guessed provider. The real providers'
    wire legs are walked on canned HTTP transports below; a real model call
    never happens anywhere in the suite."""

    timeout_s = ServiceSettings().provider_timeout_s
    api = provider_for(
        {"mode": "api", "model": "m", "endpoint": "http://api.test"}, timeout_s=timeout_s
    )
    assert isinstance(api, ApiProvider)
    local = provider_for(
        {"mode": "local", "model": "m", "endpoint": "http://ollama.test"}, timeout_s=timeout_s
    )
    assert isinstance(local, OllamaProvider)
    for mode in ("off", None, "ci"):
        with pytest.raises(ProviderError, match="maps to no provider"):
            provider_for({"mode": mode}, timeout_s=timeout_s)


async def test_the_providers_walk_their_wires_on_canned_transports() -> None:
    """The real providers' wire legs on httpx MockTransport — canned HTTP
    answers, never a model call (the suite's hard rule): the ollama provider
    posts ollama's documented chat route with the model and the prompt and
    parses `message.content`; the api provider posts the chat-style body to
    the endpoint as named and parses `choices[0].message.content`. A provider
    the project under-supplies is refused honestly, never with a guessed
    value, and a malformed answer is a named ProviderError, never a crash."""

    timeout_s = ServiceSettings().provider_timeout_s

    asked: list[httpx.Request] = []

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        content = json.dumps({"title": "de:t", "description": "de:d"})
        return httpx.Response(200, json={"message": {"content": content}})

    ollama = OllamaProvider(
        model="m",
        endpoint="http://ollama.test",
        timeout_s=timeout_s,
        transport=httpx.MockTransport(ollama_handler),
    )
    result = await ollama.translate(title="the title", description="the description", lang="de")
    assert (result.title, result.description) == ("de:t", "de:d")
    assert asked[0].url.path == "/api/chat", "ollama's documented chat route"
    body = json.loads(asked[0].content)
    assert body["model"] == "m"
    assert "de" in body["messages"][0]["content"]
    assert "the title" in body["messages"][0]["content"]

    api_asked: list[httpx.Request] = []

    def api_handler(request: httpx.Request) -> httpx.Response:
        api_asked.append(request)
        content = json.dumps({"title": "fr:t", "description": "fr:d"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    api = ApiProvider(
        model="m",
        endpoint="http://api.test/v1/chat",
        timeout_s=timeout_s,
        transport=httpx.MockTransport(api_handler),
    )
    result = await api.translate(title="t", description="d", lang="fr")
    assert (result.title, result.description) == ("fr:t", "fr:d")
    assert str(api_asked[0].url) == "http://api.test/v1/chat", "the endpoint as named"
    api_body = json.loads(api_asked[0].content)
    assert api_body["model"] == "m"
    assert api_body["messages"][0]["role"] == "user"

    # Under-supplied projects are refused honestly, never with a guessed value.
    with pytest.raises(ProviderError):
        await OllamaProvider(
            model=None, endpoint="http://ollama.test", timeout_s=timeout_s
        ).translate(title="t", description="d", lang="de")
    with pytest.raises(ProviderError):
        await ApiProvider(
            model="m", endpoint=None, timeout_s=timeout_s
        ).translate(title="t", description="d", lang="fr")

    # A malformed answer is an honest ProviderError, never a parse crash.
    def broken_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "not json"}})

    with pytest.raises(ProviderError):
        await OllamaProvider(
            model="m",
            endpoint="http://ollama.test",
            timeout_s=timeout_s,
            transport=httpx.MockTransport(broken_handler),
        ).translate(title="t", description="d", lang="de")


# --------------------------------------------------------------------------
# The provider HTTP-error wrap (KBN-94 review finding 4): a transport that
# refuses the connection lands as an honest fail, never a raw traceback
# --------------------------------------------------------------------------


class RefusingTransport(httpx.AsyncBaseTransport):
    """The provider's door refuses the connection — the transport raises, and
    the provider must wrap it into an honest ProviderError (finding 4)."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused by the endpoint", request=request)


def test_a_provider_http_error_lands_as_an_honest_fail(
    monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    """The provider's transport raises httpx.ConnectError; the provider wraps
    it into an honest ProviderError, the loop posts the fail with that text,
    and the board charges to the cap — no raw traceback escapes the loop (the
    drive completes at the empty queue instead of crashing on the
    ConnectError). KBN-94 review finding 4."""

    for name, value in {**MODE_ON, **MAX_ATTEMPTS_TWO}.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call)
    _edit(call, "the text to translate")
    jobs_token = _jobs_token(call)

    app = served_app()
    settings = _settings(token=jobs_token)
    client = _client(app, settings)
    provider = ApiProvider(
        model="m",
        endpoint="http://api.test",
        timeout_s=ServiceSettings().provider_timeout_s,
        transport=RefusingTransport(),
    )
    sleeper = RecordingSleeper(raise_after=2)

    asyncio.run(
        _drive(run_service(client, settings, provider_factory=lambda _s: provider, sleeper=sleeper))
    )

    rows = asyncio.run(_jobs("KBN-1"))
    assert rows[0].status == "failed" and rows[0].attempts == 2, (
        "the board charged the fails to the cap"
    )
    assert "unreachable" in str(rows[0].error), (
        "the honest ProviderError text landed, not a raw ConnectError traceback"
    )
    failed_events = asyncio.run(_events("KBN-1", "job.failed"))
    assert [payload["attempts"] for _t, payload in failed_events] == [1, 2]


# --------------------------------------------------------------------------
# Acceptance 3: failure-retries-honestly (the fail leg to the cap)
# --------------------------------------------------------------------------


def test_a_provider_error_retries_to_the_cap_then_lands_failed(
    monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    """The injected provider error posts the fail with its text; the board
    counts attempts — the override `translation.max_attempts=2` proves the cap
    is read from the named key, not a literal the service agreed with (the
    service never counts) — and the job lands `failed` with the error. No
    silent success, nothing lands in `i18n`."""

    for name, value in {**MODE_ON, **MAX_ATTEMPTS_TWO}.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call)
    _edit(call, "the text to translate")
    jobs_token = _jobs_token(call)

    app = served_app()
    settings = _settings(token=jobs_token)
    client = _client(app, settings)
    provider = ErrorProvider()
    sleeper = RecordingSleeper(raise_after=2)

    asyncio.run(
        _drive(run_service(client, settings, provider_factory=lambda _s: provider, sleeper=sleeper))
    )

    assert provider.calls == 2, "the board charged two fails; the job failed at the cap"
    rows = asyncio.run(_jobs("KBN-1"))
    assert rows[0].status == "failed" and rows[0].attempts == 2
    assert rows[0].error == "the provider is unreachable", "the error text landed"
    failed_events = asyncio.run(_events("KBN-1", "job.failed"))
    assert [payload["attempts"] for _type, payload in failed_events] == [1, 2]
    card = asyncio.run(_card_row("KBN-1"))
    assert json.loads(card.i18n) == {}, "a failed job lands nothing"


# --------------------------------------------------------------------------
# The CONFLICT leg: the lease died or a sibling landed it — surfaced, moved on
# --------------------------------------------------------------------------


def test_a_result_after_the_lease_died_is_surfaced_and_moved_on(
    monkeypatch: pytest.MonkeyPatch, call: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The CONFLICT leg (docs/06-jobs, KBN-94's recorded reading): the lease
    dies mid-work (the sweep requeues the job), a sibling replica claims and
    lands the result, and our late result post is answered `CONFLICT` naming
    the status — the code is surfaced (logged with its details), the loop
    moves on (it claims again), and no false success: the sibling's text is
    what landed, not ours."""

    for name, value in {**MODE_ON, **LEASE_WINDOW}.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call)
    _edit(call, "the text to translate")
    jobs_token = _jobs_token(call)

    app = served_app()
    settings = _settings(token=jobs_token)
    client = _client(app, settings)

    async def sibling_lands_it(lang: str) -> None:
        """Runs inside our provider's translate: age the lease past its window,
        sweep it back to the pool, and let a sibling claim and land it."""

        real = dtime.now
        monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=2))
        await housekeeping()  # The sweep requeues the dead lease, no attempt charged.
        sibling = await client.claim()
        assert sibling is not None, "the requeued job is claimable again"
        await client.post_result(
            sibling["job"]["id"], title="sibling text", description="sibling desc"
        )

    provider = FakeProvider(hook=sibling_lands_it)
    sleeper = RecordingSleeper(raise_after=2)

    # The board fixture's migration runs alembic's env.py, whose fileConfig
    # (disable_existing_loggers defaults to True) disabled every logger that
    # existed before it — including the service's, created at import. The
    # production service never runs a migration (it holds no database), so
    # the re-enable is the test harness's, not the service's; without it the
    # surfaced conflict has nowhere to be seen.
    logging.getLogger("kabanai_translation.loop").disabled = False

    asyncio.run(
        _drive(run_service(client, settings, provider_factory=lambda _s: provider, sleeper=sleeper))
    )

    assert any("CONFLICT" in record.getMessage() for record in caplog.records), (
        "the conflict was surfaced with its code, never swallowed"
    )
    rows = asyncio.run(_jobs("KBN-1"))
    assert rows[0].status == "done"
    card = asyncio.run(_card_row("KBN-1"))
    i18n = json.loads(card.i18n)
    assert i18n["de"]["title"] == "sibling text", (
        "the sibling's text landed, not ours — no false success"
    )
    assert sleeper.calls == [7, 7], "the loop moved on: it claimed again after the conflict"


def test_a_fail_after_the_lease_died_is_surfaced_and_the_job_still_fails_at_the_cap(
    monkeypatch: pytest.MonkeyPatch, call: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The fail-leg CONFLICT (KBN-94 review finding 3): the lease dies mid-work
    (aged + swept, the job re-queued), the fail post is answered CONFLICT — the
    loop surfaces it (logs) and moves on, re-claims, charges cleanly, and lands
    failed at the cap. The CONFLICT post consumed no charge: the board's
    attempts count only the real fails, and the routine lease race between
    replicas neither kills the service nor costs the job an attempt."""

    for name, value in {**MODE_ON, **MAX_ATTEMPTS_TWO, **LEASE_WINDOW}.items():
        monkeypatch.setenv(name, value)
    _project(call)
    _refinement_card(call)
    _edit(call, "the text to translate")
    jobs_token = _jobs_token(call)

    app = served_app()
    settings = _settings(token=jobs_token)
    client = _client(app, settings)

    aged = False

    async def die_mid_work(lang: str) -> None:
        """On the first translate: age the lease past its window and sweep it
        back to the pool, so the fail post that follows is answered CONFLICT."""
        nonlocal aged
        if aged:
            return
        aged = True
        real = dtime.now
        monkeypatch.setattr(dtime, "now", lambda: real() + timedelta(minutes=2))
        await housekeeping()  # The sweep re-queues the dead lease, no attempt charged.

    class DyingProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def translate(
            self, *, title: str, description: str, lang: str
        ) -> TranslationResult:
            self.calls += 1
            await die_mid_work(lang)
            raise ProviderError("the provider is unreachable")

    provider = DyingProvider()

    # The harness re-enables the logger alembic's fileConfig disabled (the
    # result-CONFLICT leg's comment names it); the production service never
    # runs a migration.
    logging.getLogger("kabanai_translation.loop").disabled = False
    sleeper = RecordingSleeper(raise_after=2)

    asyncio.run(
        _drive(run_service(client, settings, provider_factory=lambda _s: provider, sleeper=sleeper))
    )

    assert provider.calls == 3, "three translates: the CONFLICT one + the two charged fails"
    assert any("CONFLICT" in record.getMessage() for record in caplog.records), (
        "the fail-leg conflict was surfaced with its code, never swallowed"
    )
    rows = asyncio.run(_jobs("KBN-1"))
    assert rows[0].status == "failed" and rows[0].attempts == 2, (
        "the CONFLICT post consumed no charge; the job fails at the cap"
    )
    assert rows[0].error == "the provider is unreachable"
    failed_events = asyncio.run(_events("KBN-1", "job.failed"))
    assert [payload["attempts"] for _t, payload in failed_events] == [1, 2], (
        "only the two real fails were charged and audited"
    )
    assert sleeper.calls == [7, 7], "the loop moved on and reached the empty queue"


# --------------------------------------------------------------------------
# Acceptance 4: the-server-stays-thin (the hard rule, pinned structurally)
# --------------------------------------------------------------------------

#: Modules whose import under backend/kabanai would be the server reaching for
#: a provider: an HTTP client (the provider's door) or a model SDK. The set is
#: named constants, not settings — no operator tunes which libraries the server
#: may reach (the test_no_git.py discipline, read across). Third-party clients
#: and SDKs are matched by root; the stdlib HTTP client surfaces are matched by
#: full dotted path, so the families' non-client members (urllib.parse,
#: http.HTTPStatus) are not flagged — a guard that reports a legitimate use gets
#: worked around (KBN-24), and the server has no HTTP use today (grep empty),
#: so naming the clients is free. KBN-94 review round 1: httpx2 is a full HTTP
#: client installed in the venv, and the stdlib clients (urllib.request,
#: http.client) are the provider's door by another spelling — both belong.
FORBIDDEN_PROVIDER_IMPORTS = frozenset(
    {
        "httpx",
        "httpx2",
        "requests",
        "openai",
        "anthropic",
        "ollama",
        "genai",
        "mistralai",
        "cohere",
        "urllib.request",
        "http.client",
    }
)


def _reaches_a_provider(module: str) -> bool:
    """True if a dotted module path is the server reaching for a provider: by
    root (httpx, httpx2, requests, the model SDKs) or by the full stdlib client
    path (urllib.request, http.client). The families' other members
    (urllib.parse, http.HTTPStatus) are not clients and do not match."""
    if module in FORBIDDEN_PROVIDER_IMPORTS:
        return True
    return module.split(".")[0] in FORBIDDEN_PROVIDER_IMPORTS


BACKEND_PACKAGE = REPO_ROOT / "backend" / "kabanai"
SERVICE_PACKAGE = REPO_ROOT / "services" / "kabanai_translation"


def test_the_server_stays_thin_and_the_service_lives_outside_backend() -> None:
    """The hard rule pinned structurally (the test_no_git.py discipline: prose
    is not evidence — the guard parses, it does not grep text): no module under
    `backend/kabanai` imports an HTTP client to a provider or a model SDK, and
    no module there defines a translate action — the server stores translations
    (the queue's write path, `store_translation`) but never makes the call. The
    service code lives outside `backend/` (`services/kabanai_translation/`, the
    placement KBN-94 records), and the service — not the server — is where the
    providers live."""

    assert SERVICE_PACKAGE.is_dir(), "the service package must live outside backend/"
    assert BACKEND_PACKAGE not in SERVICE_PACKAGE.parents, "the service is not server code"

    findings: list[str] = []
    for path in sorted(BACKEND_PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _reaches_a_provider(alias.name):
                        findings.append(f"{path.relative_to(REPO_ROOT)}: imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module and _reaches_a_provider(node.module):
                    findings.append(f"{path.relative_to(REPO_ROOT)}: imports from {node.module}")
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
                node.name == "translate" or node.name.startswith("translate_")
            ):
                findings.append(f"{path.relative_to(REPO_ROOT)}: defines {node.name}")
    assert findings == [], f"the server reaches for a provider or translates: {findings}"


# --------------------------------------------------------------------------
# The service's own config: a closed model of named keys
# --------------------------------------------------------------------------


def test_the_service_config_is_a_closed_model_of_named_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service's operational constants are named keys of a closed model
    (the wrapper's config.py rule): an unknown key fails loudly, the path is
    the argument else `KABANAI_TRANSLATION_CONFIG` else the default, and a
    missing file yields the defaults."""

    from pydantic import ValidationError

    config = tmp_path / "translation.toml"
    config.write_text(
        'poll_interval_s = 11\n\n[board]\nbase_url = "http://board.test"\ntoken = "t"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("KABANAI_TRANSLATION_CONFIG", str(config))
    settings = load_settings()
    assert settings.poll_interval_s == 11
    assert settings.board.base_url == "http://board.test"
    assert settings.board.token == "t"

    # A missing file yields the defaults — the named key's default, not a literal.
    monkeypatch.setenv("KABANAI_TRANSLATION_CONFIG", str(tmp_path / "absent.toml"))
    default = ServiceSettings.model_fields["poll_interval_s"].default
    assert load_settings().poll_interval_s == default

    # An unknown key fails loudly against the closed model.
    (tmp_path / "bad.toml").write_text("nope = 1\n", encoding="utf-8")
    monkeypatch.setenv("KABANAI_TRANSLATION_CONFIG", str(tmp_path / "bad.toml"))
    with pytest.raises(ValidationError):
        load_settings()


def test_a_service_that_names_no_board_door_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The composition refuses a config that names no board door (the wrapper's
    BoardSettings precedent, read across): a service pointing nowhere is the
    silent fallback the contract forbids — the refusal is the host's to fix."""

    config = tmp_path / "translation.toml"
    config.write_text('[board]\nbase_url = ""\ntoken = ""\n', encoding="utf-8")
    monkeypatch.setenv("KABANAI_TRANSLATION_CONFIG", str(config))
    with pytest.raises(LoopError, match="names no board door"):
        service_main()


async def test_a_claim_without_settings_is_surfaced_not_guessed() -> None:
    """The loop's contract-violation guard: a claim answer without the
    job/settings the served contract names is surfaced with LoopError, never
    treated as an empty settings mapping the factory would guess at."""

    class NoSettingsClient:
        async def claim(self) -> dict[str, Any]:
            return {"job": {"id": "j", "lang": "de", "source": {"title": "t", "description": ""}}}

        async def post_result(self, job_id: str, *, title: str, description: str) -> dict[str, Any]:
            raise AssertionError("a contract violation must not post a result")

        async def post_fail(self, job_id: str, *, error: str) -> dict[str, Any]:
            raise AssertionError("a contract violation must not post a fail")

    settings = _settings(token="t")
    with pytest.raises(LoopError, match="contract violation"):
        await run_service(
            NoSettingsClient(),  # type: ignore[arg-type]
            settings,
            provider_factory=lambda _s: FakeProvider(),
        )


# --------------------------------------------------------------------------
# Acceptance 5: deployment-artifact-ships (the template artifact + its docs)
# --------------------------------------------------------------------------


def test_the_deployment_artifact_ships_and_its_settings_are_documented() -> None:
    """The unit template and the host config template land under
    `deploy/translation-service/` (the KBN-92 template-artifact precedent —
    never server code), the config template loads against the closed model,
    the unit's env key and the config keys it names are documented in docs/09
    (the hole the filing named, filled — legitimacy 1), and the module entry
    the unit runs exists."""

    artifact = REPO_ROOT / "deploy" / "translation-service"
    unit = (artifact / "translation-service.service").read_text(encoding="utf-8")
    template = artifact / "translation.toml"

    # The config template is valid against the closed model — a config that
    # does not load is a broken artifact — and ships the token empty: the
    # admin fills the door, no default stands in.
    settings = load_settings(str(template))
    assert settings.board.base_url, "the template names a board door"
    assert settings.board.token == "", "the template ships the token empty"

    # The unit names the config path env; docs/09's service-side constants
    # document it and the keys the template names (the acceptance's rule).
    assert "KABANAI_TRANSLATION_CONFIG" in unit
    docs09 = (REPO_ROOT / "docs" / "09-architecture.md").read_text(encoding="utf-8")
    for named in (
        "KABANAI_TRANSLATION_CONFIG",
        "poll_interval_s",
        "request_timeout_s",
        "provider_timeout_s",
        "board.base_url",
        "board.token",
    ):
        assert named in docs09, f"{named} is documented in docs/09"

    # The unit's ExecStart runs the module entry, which exists.
    assert "kabanai_translation" in unit
    assert (SERVICE_PACKAGE / "__main__.py").is_file()
