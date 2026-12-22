"""The password KDF: PBKDF2 from the stdlib, the stored hash carries its own parameters.

docs/08 Auth (KBN-96): the server holds no plaintext password at any point —
the verb hashes before the write, and `humans.auth_hash` carries the hash
only. The algorithm, the iteration count and the salt width are named
settings (`auth.hash_algorithm`, `auth.hash_iterations`, `auth.salt_bytes`,
docs/09 server-scoped), never literals here; the stdlib KDF is PBKDF2
(`hashlib.pbkdf2_hmac`), the candidate the filing named for a stdlib-only
build.

A stored hash is self-describing — `pbkdf2$<algorithm>$<iterations>$<salt>$<hash>`,
every part hex or decimal as named — so verification reads the parameters the
hash was written with: moving a setting re-hashes only new writes and never
locks an existing hash out. A stored value that names no verifiable hash
(wrong part count, an algorithm `hashlib` does not know, bytes that are not
hex) verifies nothing — it answers False, never a traceback: the login door
refuses `BAD_CREDENTIALS` either way, and which half failed is never named.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from .config import resolve_system_settings

#: The stamp's family word and field separator. The stamp is
#: `pbkdf2$<algorithm>$<iterations>$<salt_hex>$<hash_hex>` — five `$`-separated
#: parts, the first naming the family, so a future KDF joins as a new family
#: word and old stamps keep verifying under theirs.
FAMILY = "pbkdf2"
SEPARATOR = "$"
PARTS = 5


def hash_password(password: str) -> str:
    """The password as a self-describing stamp; the plaintext exists only here.

    The salt is generated per password (`secrets.token_bytes`), so two humans
    with the same password store different hashes. An algorithm `hashlib` does
    not know raises its own error at this call — an operator's misconfiguration
    of `auth.hash_algorithm`, the `serving.mcp_path` precedent of docs/09: it
    surfaces loudly rather than as a startup refusal or a silent fallback.
    """

    settings = resolve_system_settings().auth
    salt = secrets.token_bytes(settings.salt_bytes)
    digest = hashlib.pbkdf2_hmac(
        settings.hash_algorithm, password.encode("utf-8"), salt, settings.hash_iterations
    )
    return SEPARATOR.join(
        (
            FAMILY,
            settings.hash_algorithm,
            str(settings.hash_iterations),
            salt.hex(),
            digest.hex(),
        )
    )


def verify_password(password: str, stored: str) -> bool:
    """Whether the password matches the stored stamp; anything else is False.

    The comparison is constant-time (`hmac.compare_digest`) over the digest
    bytes. A stored value that will not parse verifies nothing — the answer is
    False, never an exception, because the login door answers `BAD_CREDENTIALS`
    for a wrong password and a damaged stamp alike, and a traceback out of a
    login would answer a different question than the one asked.
    """

    parts = stored.split(SEPARATOR)
    if len(parts) != PARTS or parts[0] != FAMILY:
        return False
    _, algorithm, iterations, salt_hex, hash_hex = parts
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        rounds = int(iterations)
    except ValueError:
        return False
    try:
        digest = hashlib.pbkdf2_hmac(algorithm, password.encode("utf-8"), salt, rounds)
    except ValueError:
        # An algorithm this stamp names that `hashlib` does not know: the
        # stamp verifies nothing, the same honest False as any mismatch.
        return False
    return hmac.compare_digest(digest, expected)
