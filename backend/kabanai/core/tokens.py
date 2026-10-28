"""API tokens: sha256-hashed at rest, project-scoped, expiring (docs/03, docs/09-security).

Raw values exist only in the response that mints them; every later check
hashes the presented value and compares. Scope vocabulary:
`project:<project_id>` for board tools, `jobs:<kind>` for job services.
"""

from __future__ import annotations

import hashlib
import secrets

RAW_TOKEN_BYTES = 32
PROJECT_SCOPE = "project:"
JOBS_SCOPE = "jobs:"
BEARER_PREFIX = "Bearer "


def new_raw_token() -> str:
    return secrets.token_hex(RAW_TOKEN_BYTES)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def project_scope(project_id: str) -> str:
    return f"{PROJECT_SCOPE}{project_id}"


def jobs_scope(kind: str) -> str:
    return f"{JOBS_SCOPE}{kind}"


def scope_named(scope: str) -> bool:
    """True when a scope carries vocabulary AND names something (docs/09-security).

    `project:` alone names nothing, so it is not a scope: a typo there must fail at
    minting time, not turn into a scope nothing can ever satisfy.
    """

    return any(
        scope.startswith(prefix) and len(scope) > len(prefix)
        for prefix in (PROJECT_SCOPE, JOBS_SCOPE)
    )


def project_scopes_of(scopes: list[str]) -> list[str]:
    return [
        scope.removeprefix(PROJECT_SCOPE) for scope in scopes if scope.startswith(PROJECT_SCOPE)
    ]


def bearer_presentation(header: str) -> str:
    """The raw token inside an `Authorization: Bearer <api token>` header (docs/06).

    A header that is not bearer-shaped presents nothing: the answer is the empty
    string, so `authenticate` reports `UNKNOWN_TOKEN` rather than inventing a
    code for a scheme this server does not speak.
    """

    if not header.startswith(BEARER_PREFIX):
        return ""
    return header.removeprefix(BEARER_PREFIX).strip()
