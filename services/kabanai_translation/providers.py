"""The providers the loop maps `translation.mode` onto (docs/09-external-work).

docs/09's loop names "translate (ollama/API per project settings)": the
project's resolved `translation.mode` picks the provider family — `api` the API
provider, `local` the ollama provider — and `translation.model` /
`translation.endpoint` parameterize it. The values arrive from the claim
answer (docs/06-jobs, KBN-94's recorded reading): the board is the single
source of truth, and the service names no provider default of its own — a
project that names a mode without the field its provider needs gets an honest
`ProviderError` (the fail post carries the text), never a guessed endpoint.

The providers are the only code in this repository that calls a model, and
they live here — outside `backend/` — because the server never makes model
calls and never translates (docs/09 hard rule, pinned by
tests/test_translation_service.py). The tests run on fakes and on canned HTTP
transports; a real model call never happens in the suite.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .config import ServiceSettings


@dataclass(frozen=True)
class TranslationResult:
    """One card's translated text: the title and description in the job's lang."""

    title: str
    description: str


class ProviderError(Exception):
    """The provider could not translate; the text rides the fail post.

    The fail post carries the error text and the board counts attempts
    (docs/06-jobs) — a provider failure is surfaced to the board, never
    swallowed into a retry of the service's own or a false success.
    """


class TranslationProvider(Protocol):
    """What the loop calls per job: translate the source into the job's lang."""

    async def translate(self, *, title: str, description: str, lang: str) -> TranslationResult: ...


#: The factory the loop calls per job: the claim answer's resolved settings in,
#: the provider for this project's mode out. Injected by the tests (fakes — no
#: real model call anywhere in the suite), composed by `build_provider_factory`
#: in production.
ProviderFactory = Callable[[Mapping[str, Any]], TranslationProvider]


def _prompt(*, title: str, description: str, lang: str) -> str:
    """The minimal instruction the providers send: translate, reply JSON.

    The docs name no setting for the service-side prompt (the board's
    `guidance.*` keys are the server's); the provider builds the instruction
    from the job's own fields. Recorded as a forced decision (KBN-94): a
    Guidance-style setting is a candidate the docs do not name.
    """
    return (
        f"Translate the card title and description into the language {lang!r}. "
        'Reply with JSON only, shaped {"title": "...", "description": "..."}.\n'
        f"Title: {title}\n"
        f"Description: {description}"
    )


def _parse_content(content: str, *, provider: str) -> TranslationResult:
    """The model's JSON answer, or an honest ProviderError naming the failure."""
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ProviderError(
            f"the {provider} provider answered text that is not JSON: {exc}"
        ) from exc
    if not isinstance(parsed, dict) or "title" not in parsed or "description" not in parsed:
        raise ProviderError(f"the {provider} provider's JSON answers no title/description")
    title, description = parsed["title"], parsed["description"]
    if not isinstance(title, str) or not isinstance(description, str):
        raise ProviderError(f"the {provider} provider's JSON title/description are not text")
    return TranslationResult(title=title, description=description)


class OllamaProvider:
    """The local provider: ollama's documented chat route (docs/08: local)."""

    def __init__(
        self,
        *,
        model: str | None,
        endpoint: str | None,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._endpoint = endpoint
        self._timeout_s = timeout_s
        self._transport = transport

    async def translate(self, *, title: str, description: str, lang: str) -> TranslationResult:
        if not self._model:
            raise ProviderError(
                "the project names no translation.model for the local (ollama) provider"
            )
        if not self._endpoint:
            raise ProviderError(
                "the project names no translation.endpoint for the local (ollama) provider"
            )
        prompt = _prompt(title=title, description=description, lang=lang)
        body = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s, transport=self._transport
            ) as client:
                response = await client.post(f"{self._endpoint}/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise ProviderError(f"the ollama endpoint is unreachable: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(f"the ollama endpoint answered {response.status_code}")
        try:
            content = response.json()["message"]["content"]
        except (KeyError, ValueError, TypeError) as exc:
            raise ProviderError(
                f"the ollama endpoint answered a body without message.content: {exc}"
            ) from exc
        return _parse_content(str(content), provider="ollama")


class ApiProvider:
    """The API provider: a chat-completions-style call to the named endpoint.

    The docs name the mode and the settings, not the wire protocol (KBN-94's
    recorded reading): the provider posts the chat-style JSON body to the
    endpoint as named — the operator wires the endpoint to a route that answers
    the chat-completions shape — and parses the de facto
    `choices[0].message.content` answer. No auth header rides: the board's
    settings name no API key, and the service invents none.
    """

    def __init__(
        self,
        *,
        model: str | None,
        endpoint: str | None,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._endpoint = endpoint
        self._timeout_s = timeout_s
        self._transport = transport

    async def translate(self, *, title: str, description: str, lang: str) -> TranslationResult:
        if not self._model:
            raise ProviderError("the project names no translation.model for the api provider")
        if not self._endpoint:
            raise ProviderError("the project names no translation.endpoint for the api provider")
        prompt = _prompt(title=title, description=description, lang=lang)
        body = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s, transport=self._transport
            ) as client:
                response = await client.post(self._endpoint, json=body)
        except httpx.HTTPError as exc:
            raise ProviderError(f"the api endpoint is unreachable: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(f"the api endpoint answered {response.status_code}")
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise ProviderError(
                f"the api endpoint answered a body without choices[0].message.content: {exc}"
            ) from exc
        return _parse_content(str(content), provider="api")


def provider_for(claim_settings: Mapping[str, Any], *, timeout_s: float) -> TranslationProvider:
    """The mapping docs/09 names: `translation.mode` api|local -> provider.

    The claim answer's resolved settings in, the provider out. A mode the
    mapping does not name (`off`, unknown, absent) is refused with a named
    ProviderError — never a guessed provider: a job enqueued while the mode was
    on stays claimable after a flip to `off` (docs/03), and that job's honest
    landing is the fail post carrying the text.
    """

    mode = claim_settings.get("mode")
    model = claim_settings.get("model")
    endpoint = claim_settings.get("endpoint")
    if mode == "api":
        return ApiProvider(model=model, endpoint=endpoint, timeout_s=timeout_s)
    if mode == "local":
        return OllamaProvider(model=model, endpoint=endpoint, timeout_s=timeout_s)
    raise ProviderError(
        f"translation.mode {mode!r} maps to no provider; the queue's jobs need "
        "'api' or 'local' (docs/09: ollama/API per project settings)"
    )


def build_provider_factory(settings: ServiceSettings) -> ProviderFactory:
    """The production factory: the real providers, paced by the service config."""

    def factory(claim_settings: Mapping[str, Any]) -> TranslationProvider:
        return provider_for(claim_settings, timeout_s=settings.provider_timeout_s)

    return factory
