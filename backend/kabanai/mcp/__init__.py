"""The MCP door: one MCPServer, one streamable-HTTP ASGI app (docs/06, docs/09 `mcp/`).

This is the composition root of the second door, so it holds wiring and nothing
else: the server object, the auth settings, the tool registry installed in a loop,
the one ASGI app. Every rule is in a module service; every handler in `tools.py`
calls one service function (docs/09: "MCP and REST are thin transports over the
same services").

Three shapes are load-bearing, all *verified* against the pinned `mcp` 2.3.0:

* a door is **constructed per server instance**, never module-level shared: the SDK's
  `StreamableHTTPSessionManager.run()` is one-shot per instance
  (`RuntimeError: … can only be called once per instance`), and several boards run
  over this codebase (uvicorn, a test, a second test);
* `streamable_http_app()` is called **exactly once** per door and its session manager
  captured right after — the property is replaced by the next such call and raises
  before the first one;
* the parent app's lifespan must enter `manager.run()`, because Starlette does not
  run a mounted sub-app's own lifespan.

The mount point and the audience pair the MCP stack needs are settings
(`serving.mcp_path`, `serving.origin`) — read once at construction, since a mount
path and an audience are structural, not per-call values.
"""

from __future__ import annotations

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route

from ..core.config import resolve_system_settings
from .tools import TOOLS
from .verifier import BoardVerifier

#: What a client sees in `initializeResult`: prose for the agent, never a rule.
SERVER_NAME = "kabanai"
SERVER_DESCRIPTION = "The kabanai board: cards, attempts, leases and branch reports."
SERVER_INSTRUCTIONS = (
    "Work through these tools only: read a card before you claim it, claim a lease,"
    " report the branch state you actually produced, close the attempt you opened."
    " A refusal is structured — read its code and its `legal` set, do not guess."
)


class Door:
    """One server's MCP door: the server object, the ASGI app, the session manager."""

    def __init__(self) -> None:
        settings = resolve_system_settings()
        self.path: str = settings.serving.mcp_path
        # The audience pair comes from settings. `model_validate` rather than the
        # generated constructor because the settings keep a URL a plain string (a URL-typed
        # field would make pydantic warn on every settings dump): the SDK's own model is
        # what checks the shape, so a malformed `serving.origin` fails at construction —
        # with the same named key behind it either way.
        auth = AuthSettings.model_validate(
            {
                "issuer_url": settings.serving.origin,
                "resource_server_url": f"{settings.serving.origin}{self.path}",
                # We present a board token, not an OAuth-issued one, so the audience is
                # ours to validate: the SDK's own check would compare a `resource` field
                # no board token carries (*verified: unset + resource_server_url set
                # raises MCPDeprecationWarning).
                "validate_token_resource": False,
            }
        )
        self.server = MCPServer(
            name=SERVER_NAME,
            description=SERVER_DESCRIPTION,
            instructions=SERVER_INSTRUCTIONS,
            auth=auth,
            token_verifier=BoardVerifier(),
        )
        for handler in TOOLS:
            self.server.add_tool(handler)
        self.app = self.server.streamable_http_app(
            # The door answers the whole configured path (`POST /mcp`, docs/06):
            # the SDK registers its route at exactly this string, so the parent
            # app must not `mount(serving.mcp_path, self.app)` — a `Mount`
            # compiles `path + "/{path:path}"` and rewrites only `root_path`, so
            # `POST /mcp` never matches it (307 from the slash redirect), and the
            # retried `POST /mcp/` reaches a child whose own route still expects
            # `/mcp` and answers 404 (*verified on these versions, against what
            # docs/mcp-sdk-2.3.0-recipe.md §3 recorded). The parent forwards the
            # paths in `paths` below and nothing else.
            streamable_http_path=self.path,
            json_response=True,
            stateless_http=True,
            # The board answers whatever Host its clients send (a laptop, a build box,
            # `board.local` in tests); an origin allowlist is what a deployment behind
            # a proxy should set instead — see docs/mcp-sdk-2.3.0-recipe.md §4.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        #: Capture it now: the next `streamable_http_app()` call replaces it, and
        #: before the first call the property raises.
        self.manager = self.server.session_manager
        #: Every path this ASGI app answers: the configured `serving.mcp_path`,
        #: plus the `/.well-known/oauth-protected-resource…` companion the SDK
        #: registers next to it for the authorization spec. Read off the built app
        #: rather than spelled out here, so the parent's forwarding gate and the
        #: door cannot drift apart if the SDK adds a path of its own (docs/09).
        self.paths: tuple[str, ...] = tuple(
            route.path for route in self.app.routes if isinstance(route, Route)
        )
