"""Bearer -> actor for the MCP door (docs/06 auth, docs/09 `mcp/`).

No second auth here: `verify_token` asks the same `authenticate` a REST route
calls, so a level / role / scope check cannot be skipped by choosing one door
over the other.

The one thing this file translates is the *shape* of a refusal. The SDK's
verifier protocol can answer only "usable" or "not usable" — returning None
becomes `401 invalid_token` in the SDK's own words, with no body of ours
(docs/06: the status is the transport's choice). A bearer that maps to an
actor but not to the project a tool acts on is *not* refused here: the door
opens and the handler's own `authenticate` answers `SCOPE_DENIED` as the
body the docs name. Refusing a cross-project bearer at the door would turn a
named contract into a bare 401.
"""

from __future__ import annotations

import json

from mcp.server.auth.provider import AccessToken

from ..core.db import readonly
from ..core.errors import Rejected
from ..modules.actors.repo import find_token
from ..modules.actors.service import authenticate


class BoardVerifier:
    """The door's auth gate: a bearer is whatever `authenticate` says it is."""

    async def verify_token(self, token: str) -> AccessToken | None:
        """Who the raw bearer presents, or None when it presents nobody.

        Revoked and expired tokens are refused by `authenticate` (`UNKNOWN_TOKEN`),
        which is what the protocol asks for: None, i.e. `401 invalid_token`.
        """

        try:
            async with readonly() as conn:
                who = await authenticate(conn, presentation=token)
                row = await find_token(conn, token)
        except Rejected:
            return None
        if row is None:
            return None
        return AccessToken(
            token=token,
            client_id=who.id,
            scopes=json.loads(row.project_scopes),
            claims={"kind": who.kind, "name": who.name},
        )
