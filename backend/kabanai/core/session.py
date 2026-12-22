"""The session cookie: stdlib HMAC signing, no session table (docs/08 Auth, KBN-96).

The card's narrower reading: a server-side signed cookie over the `humans`
table — no docs/03 DDL change, no session row — because itsdangerous is absent
and adding a dependency for one cookie is the wider path. The signing is
stdlib `hmac`/`hashlib` (SHA-256), and the secret is the named setting
`auth.session_secret` (docs/09): unset, the server generates one at startup
and holds it in process memory, so a restart ends every session and a
multi-process deployment names the key so every process shares it.

The cookie carries the actor's id — never the password, never the hash — and
it never authenticates an MCP tool call: the door stays bearer-only (docs/06,
M5 amendment). Its attributes are structural, not operational: `HttpOnly` (the
page's scripts never read it), `SameSite=Lax` (a cross-site POST carries no
cookie), `Path=/` (it rides every route), and no `Max-Age` — a session cookie,
it dies with the browser. The cookie's name is a module constant in the
`BEARER_PREFIX` shape of `core/tokens.py`: a wire identifier the server and
the browser agree on, not an operational tuning value.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from starlette.responses import Response

from .config import resolve_system_settings

#: The cookie's name — a wire identifier, the `BEARER_PREFIX` precedent.
SESSION_COOKIE = "kabanai_session"

#: The generated secret, held for the process when `auth.session_secret` is
#: unset. Only the generated value is cached: a configured secret is read per
#: call, so a test that moves the key between calls is answered by the key it
#: moved to.
_generated: str | None = None


def session_secret() -> bytes:
    """The signing key: the named setting, else one generated per process."""

    configured = resolve_system_settings().auth.session_secret
    if configured is not None:
        return configured.encode("utf-8")
    global _generated
    if _generated is None:
        _generated = secrets.token_hex(32)
    return _generated.encode("utf-8")


def session_cookie_value(actor_id: str) -> str:
    """The cookie value: the payload, then its signature — `<payload>.<sig>`."""

    payload = base64.urlsafe_b64encode(actor_id.encode("utf-8")).decode("ascii")
    signature = hmac.new(
        session_secret(), payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{payload}.{signature}"


def verify_session(value: str) -> str | None:
    """The actor id a cookie value signs over, or None when it presents nobody.

    A value that is not the `<payload>.<sig>` shape, a signature that does not
    match in constant time, or a payload that is not the actor id it was
    written with all present nobody: the UI doors fall through to the bearer,
    and the bearer path's own refusal answers when that carries nothing either.
    """

    payload, _, signature = value.rpartition(".")
    if not payload or not signature:
        return None
    expected = hmac.new(
        session_secret(), payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return None
    try:
        return base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def set_session_cookie(response: Response, actor_id: str) -> None:
    """Set the login answer's cookie: the structural attributes, one place."""

    response.set_cookie(
        SESSION_COOKIE,
        session_cookie_value(actor_id),
        httponly=True,
        samesite="lax",
        path="/",
    )
