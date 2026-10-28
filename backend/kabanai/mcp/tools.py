"""MCP tool handlers: one function per docs/06 tool, one service call per handler.

The rules stay in the module services; what a handler does is resolve the names its
arguments carry to ids, ask the door for one connection, call one service function
and hand back its result. A refusal is rendered here, once: the SDK swallows an
unhandled exception into `Error executing tool <name>` and logs the original
(*verified* against 2.3.0), so letting `Rejected` escape would lose the code, the
message and the `legal` set the docs name as the contract.

`TOOLS` is the registry the door installs; the order here is the order of the
docs/06 table, so the tool list a client discovers reads like the doc.
"""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.auth.middleware.auth_context import get_access_token

from ..core.db import readonly
from ..core.errors import Rejected, refusal
from ..modules.actors.service import present


def _presented() -> str:
    """The raw bearer the door authenticated, or "" when the call came with none.

    The MCP stack authenticates before a handler runs (`AuthContextMiddleware`), so a
    handler reads the actor handle here rather than parsing a header again. With no
    bearer — the in-process client, or any call that never got auth — `authenticate`
    reports `UNKNOWN_TOKEN`, which is a refusal, not a crash.
    """

    token = get_access_token()
    return "" if token is None else token.token


async def whoami() -> dict[str, object]:
    """docs/06 `whoami`: actor id, level, project scopes, current live lease if any.

    Answered by `actors.service.present`, the same call REST's `GET /whoami` makes.
    """

    try:
        async with readonly() as conn:
            return await present(conn, presentation=_presented())
    except Rejected as exc:
        return refusal(exc)


TOOLS: list[Callable[..., object]] = [whoami]
