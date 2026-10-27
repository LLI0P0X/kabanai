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


def new_raw_token() -> str:
    return secrets.token_hex(RAW_TOKEN_BYTES)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def project_scope(project_id: str) -> str:
    return f"{PROJECT_SCOPE}{project_id}"


def jobs_scope(kind: str) -> str:
    return f"{JOBS_SCOPE}{kind}"


def project_scopes_of(scopes: list[str]) -> list[str]:
    return [
        scope.removeprefix(PROJECT_SCOPE) for scope in scopes if scope.startswith(PROJECT_SCOPE)
    ]
