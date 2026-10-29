# MCP Python SDK 2.3.0 — verified recipe for `POST /mcp`

Implementation reference for wiring the board's MCP endpoint. Every signature below
was **read from the installed package** (`.venv/lib/python3.13/site-packages/mcp/`,
`mcp==2.3.0` + `mcp_types==2.3.0`), and the whole flow (custom verifier → actor inside
a tool handler → `POST /mcp` mounted in FastAPI → driven by the SDK's own client over
ASGI) was **executed** against it. Items marked *verified* come from that run, not from
memory of the v1 SDK.

Sources of truth, in the order that paid off:

1. **`grep`/`inspect` over the installed package** — the only source guaranteed to match
   the pinned version. `inspect` gives exact signatures but drowns in pydantic boilerplate
   in `dir()` output; targeted `grep` was more precise.
2. **Official v2 docs** — [py.sdk.modelcontextprotocol.io](https://py.sdk.modelcontextprotocol.io/)
   ([Testing](https://py.sdk.modelcontextprotocol.io/get-started/testing/),
   [Add to an existing app](https://py.sdk.modelcontextprotocol.io/run/asgi/),
   [Authorization](https://py.sdk.modelcontextprotocol.io/run/authorization/),
   [Migration](https://py.sdk.modelcontextprotocol.io/migration/)). Current for 2.x, and
   they supply what source alone can't show: the recommended in-memory `Client(...)` test path.
3. **Two ~20-line probes run with the project venv.** They surfaced six facts that appear
   in neither docs nor signatures (flagged *verified* below).

Docs → source → run is the optimal order: docs answer "what exists", source gives exact
signatures, running kills guessing.

---

## 1. Tools

```python
from mcp.server.mcpserver import MCPServer   # also re-exported as mcp.server.MCPServer — same object (verified)
from mcp_types import Tool, ToolAnnotations  # mcp.types.Tool is the same object (verified)
```

`MCPServer.__init__` (`mcp/server/mcpserver/server.py:160-184`, the parts that matter):

```python
MCPServer(name=None, title=None, description=None, instructions=None, website_url=None,
          icons=None, version="", auth_server_provider=None,
          token_verifier: TokenVerifier | None = None, *,
          tools: list[Tool] | None = None, resources=None, extensions=None, debug=False,
          log_level="INFO", warn_on_duplicate_resources=True, warn_on_duplicate_tools=True,
          warn_on_duplicate_prompts=True, dependencies=None, lifespan=...,
          auth: AuthSettings | None = None, resource_security=..., request_state_security=None,
          cache_hints=None, subscriptions=None,
          middleware: Sequence[ServerMiddleware] | None = None)
```

Registration (`server.py:647`, `tools/tool_manager.py:39`):

```python
@mcp_server.tool(name=None, title=None, description=None, annotations=None, icons=None,
                 meta=None, structured_output=None)     # decorator returns fn unchanged
async def claim_task(card_key: str) -> dict[str, object]: ...

mcp_server.add_tool(fn, name="claim_task", ...)         # same params — for registration in a loop
mcp_server.remove_tool("claim_task")
mcp_server.list_tools() -> list[mcp_types.Tool]
```

- **Dynamic registration in a loop: yes.** `for spec in SPECS: mcp_server.add_tool(handler, name=spec.name)`.
  The input schema is always derived from the Python signature (`Tool.from_function`,
  `tools/base.py:65`); there is no "schema by hand" API. `MCPServer(tools=[...])` accepts the
  *internal* `mcp.server.mcpserver.tools.base.Tool` objects, whose `fn` / `parameters` /
  `fn_metadata` are mandatory — you do not inject a hand-written `inputSchema`.
- Lambdas need an explicit name (`ValueError: You must provide a name for lambda functions`).
  Names are checked against `TOOL_NAME_REGEX = ^[A-Za-z0-9._-]{1,128}$`
  (`mcp/shared/tool_name_validation.py:21`) — that **warns, it does not raise**.
- *Verified:* a bare `-> dict` return annotation yields `structured_content=None`, while
  `-> dict[str, object]` populates `structured_content`. For the structured
  `{error: {code, message, legal}}` payloads promised by `docs/06-mcp-api.md`, annotate concretely.
- `annotations` is a `mcp_types.ToolAnnotations`.

---

## 2. `token_verifier` and how a handler sees the actor

```python
# mcp/server/auth/provider.py:124
class TokenVerifier(Protocol):
    """Protocol for verifying bearer tokens."""
    async def verify_token(self, token: str) -> AccessToken | None: ...
```

`AccessToken` (`mcp/server/auth/provider.py`, pydantic): required `token`, `client_id`,
`scopes`; optional `expires_at`, `resource`, `subject`, `claims`. Rejection means
**return `None`** — your own `Rejected` must not escape here. `verify_token` **must be a
coroutine function**: the bearer backend awaits it (*verified* — a sync stand-in produced
`TypeError: object AccessToken can't be used in 'await' expression`).

Our bridge (actor id in `client_id`, everything else in `claims`; `find_token` needs a
`conn`, so the verifier owns its own session):

```python
class BoardVerifier:
    def __init__(self, session_factory):
        self._sf = session_factory

    async def verify_token(self, token: str) -> AccessToken | None:
        async with self._sf() as conn:
            row = await find_token(conn, token)          # modules/actors/repo.py:146
        if row is None or row.revoked_at or row.expires_at < now_text():
            return None                                  # -> 401 invalid_token
        return AccessToken(token=token, client_id=row.actor_id,
                           scopes=row.project_scopes,     # core/tokens.py project:<id>
                           claims={"level": row.level})
```

Mandatory configuration (*verified*, `server.py:250-256`):

```python
if self.settings.auth is not None:
    if auth_server_provider and token_verifier:
        raise ValueError("Cannot specify both auth_server_provider and token_verifier")
    if not auth_server_provider and not token_verifier:
        raise ValueError("Must specify either auth_server_provider or token_verifier when auth is enabled")
elif auth_server_provider or token_verifier:
    raise ValueError("Cannot specify auth_server_provider or token_verifier without auth settings")
```

So `token_verifier` **requires** `auth=AuthSettings(...)`. In `AuthSettings`
(`mcp/server/auth/settings.py:20`) both `issuer_url` and `resource_server_url` are required
(there is **no `base_url`** in v2); leaving `validate_token_resource` unset while
`resource_server_url` is set raises an `MCPDeprecationWarning`, and a validator rejects
`validate_token_resource` without `resource_server_url`. We validate the audience ourselves,
so pin it to `False`:

```python
from mcp.server.auth.settings import AuthSettings

auth=AuthSettings(issuer_url="https://board.example", resource_server_url="https://board.example/mcp",
                  validate_token_resource=False, required_scopes=["project:kaban"])
```

The SDK then wires the stack itself (`mcp/server/lowlevel/server.py:786-824`):
`AuthenticationMiddleware(BearerAuthBackend(token_verifier, ...))` + `AuthContextMiddleware`,
with the MCP route wrapped in `RequireAuthMiddleware(app, required_scopes, resource_metadata_url)`.
The scheme check is case-insensitive and the prefix is cut with `auth_header[7:]`
(`auth/middleware/bearer_auth.py:56-63`). Missing/bad token → 401
`{"error":"invalid_token"}` plus `WWW-Authenticate: ... resource_metadata="…/.well-known/oauth-protected-resource/mcp"`
(*verified*); wrong scope → 403 `insufficient_scope`.

Reading the actor inside a handler (*verified*, works both over HTTP and under ASGI):

```python
from mcp.server.auth.middleware.auth_context import get_access_token   # -> AccessToken | None  (auth_context.py:13)
from mcp.server.mcpserver import Context          # injected by ANNOTATION, not positionally

@mcp_server.tool()
async def whoami(ctx: Context) -> dict[str, object]:
    tok = get_access_token()
    return {"actor": tok.client_id, "level": (tok.claims or {})["level"], "scopes": tok.scopes}
```

- The `Context` parameter is found by annotation (`mcp.server.mcpserver.utilities.context_injection.find_context_parameter`),
  so the name `ctx` is convention only.
- The more idiomatic fit for our shared service layer is a resolver parameter
  (`mcp/server/mcpserver/resolve.py:102` — `Annotated[T, Resolve(fn)]`): one resolver does
  token → actor per call and injects a typed `Actor` straight into the service call.
- Per-call hook: `mcp.server.context.ServerMiddleware` — `(ctx, call_next) -> result`,
  registered via `MCPServer(middleware=[...])`; wraps every request *and* notification
  (`ctx.request_id is None` ⇒ notification).
- `mcp.server.mcpserver.authenticated_principal` is **not** the actor handle — it belongs to
  request-state binding (`(client_id, issuer, subject)`).

---

## 3. Mounting: exactly `POST /mcp`

```python
# mcp/server/mcpserver/server.py:1288
def streamable_http_app(self, *, streamable_http_path: str = "/mcp",
                        json_response: bool = False, stateless_http: bool = False,
                        event_store: EventStore | None = None, retry_interval: int | None = None,
                        max_request_body_size: int = DEFAULT_MAX_REQUEST_BODY_SIZE,
                        session_idle_timeout: float | None = ..., max_sessions: int | None = ...,
                        transport_security: TransportSecuritySettings | None = None,
                        host: str = "127.0.0.1") -> Starlette
```

The default path is already `/mcp`. Both layouts work (*verified*): `app.mount("/", mcp_app)`
with the default path (declare our own routes **before** the mount), or
`streamable_http_app(streamable_http_path="/")` + `app.mount("/mcp", mcp_app)`.

The trap: the returned Starlette carries `lifespan=lambda app: session_manager.run()`
(`lowlevel/server.py:851`), but Starlette **does not run a mounted sub-app's lifespan** →
`RuntimeError: Task group is not initialized. Make sure to use run().` (*verified*). Fix:

```python
import contextlib
from fastapi import FastAPI
from mcp.server.transport_security import TransportSecuritySettings

mcp_app = mcp_asgi.streamable_http_app(json_response=True, stateless_http=True,
                                       transport_security=TransportSecuritySettings(
                                           enable_dns_rebinding_protection=False))
mgr = mcp_asgi.session_manager        # property (server.py:314); capture it NOW — the next
                                      # streamable_http_app() call replaces it; before that call it raises

@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    async with mgr.run():             # @asynccontextmanager; exactly one run() per manager instance
        yield

app = FastAPI(lifespan=lifespan)

@app.get("/health")
async def health() -> dict:
    return {"ok": True}

app.mount("/", mcp_app)               # -> POST /mcp
```

- `StreamableHTTPSessionManager` (`mcp/server/streamable_http_manager.py:45`, `run()` at `:131`
  — "can only be called once per instance") and `StreamableHTTPASGIApp(session_manager)`
  (`:420`, a plain ASGI callable, plus `handle_request(scope, receive, send)` at `:176`) are
  available if we want to build the routes ourselves.
- `stateless_http=True, json_response=True` works (*verified*) and is the right default for the
  MVP: no `MCP-Session-Id` state, simpler tests, scale-out friendly.
- `host="127.0.0.1"` is not cosmetic — see §4 transport security.

---

## 4. Testing

Two tiers (docs' recommendation + *verified* here):

```python
# Tier 1: tool logic, no HTTP — but get_access_token() is None here (no transport, no auth)
from mcp import Client                      # dataclass, mcp/client/client.py:267
async with Client(mcp_asgi, raise_exceptions=True) as c:
    r = await c.call_tool("whoami", {})     # in-process: no JSON-RPC framing, no auth header

# Tier 2: auth + transport, real MCP client over ASGI (no port, no server process)
import httpx2                               # mcp 2.3.0 depends on httpx2 (2.16), not only httpx (0.28)
from mcp.client.streamable_http import streamable_http_client   # :712

http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://board.local",
                          headers={"Authorization": "Bearer tok-alice"})
async with app.router.lifespan_context(app):          # REQUIRED: ASGITransport never sends lifespan events
    async with Client(streamable_http_client("http://board.local/mcp", http_client=http),
                       raise_exceptions=True) as c:
        r = await c.call_tool("whoami", {})
        assert r.structured_content["actor"] == "actor_alice"
```

- `Client.server` accepts `Server | MCPServer | Transport | StdioServerParameters | str`;
  keyword-only options include `raise_exceptions: bool = False` and
  `mode: ConnectMode = "auto"` (modern protocol, probes `server/discover`) vs `"legacy"`.
- `create_connected_server_and_client_session` **does not exist** in 2.3.0 — `mcp.shared.memory`
  only exports `create_client_server_memory_streams` / `create_context_streams`.
- Minimal raw wire request, *verified* against this build:

  ```json
  {"jsonrpc":"2.0","id":1,"method":"initialize","params":{
     "protocolVersion":"2025-06-18","clientInfo":{"name":"p","version":"0"},"capabilities":{}}}
  ```

  `initialize` answers `mcp-session-id`; `notifications/initialized` → 202.
  `Accept: text/plain` → `406` with `{"code":-32600,"message":"Not Acceptable: Client must a…"}`;
  no `Accept` header, `Accept: application/json`, and both types → 200. On the legacy path
  `MCP-Protocol-Version` was **not enforced** (`tools/list` without it returned 200) — do not
  rely on it; send it anyway.
- `TransportSecuritySettings` (`mcp/server/transport_security.py:20`):
  `enable_dns_rebinding_protection: bool = True`, `allowed_hosts: list[str] = []`,
  `allowed_origins: list[str] = []`. When `transport_security is None` **and** `host` is one of
  `127.0.0.1`/`localhost`/`::1`, the SDK auto-installs a localhost allowlist
  (`lowlevel/server.py:732-758`), so a probe with `Host: board.local` **failed** until DNS-rebinding
  protection was disabled (*verified*). For production FastAPI behind a proxy, set an explicit
  allowlist instead of disabling it.
- A rejected token is a clean 401 **at the door** and a nested error **at the client**:
  * door level (*verified*): `POST {origin}{path}` with `Authorization: Bearer not-a-token`
    answers `401`, body says `invalid_token` — the SDK's words, none of ours; auth runs before
    the JSON-RPC body is parsed (a `{"jsonrpc":"2.0","method":"probe"}` body is enough).
  * client level (*verified*): the same refusal arrives as
    `MCPError(-32603, "Server returned an error response")` inside **three** nested
    `ExceptionGroup`s (each `unhandled errors in a TaskGroup`), so `pytest.raises(MCPError)`
    does **not** match it — `pytest.raises` unwraps only a one-deep single-exception group.
    Read it with `except* MCPError`, or assert on the door's answer instead of the client's.
- Recommended split for this repo: unit tier = in-process `Client` with the actor supplied by a
  `Resolve` dependency override (so auth-independent tool logic stays testable); integration
  tier = the ASGI app + real MCP client + a real token from `modules/actors/service.py:issue_token`.

---

## 5. v1 → 2.3.0 traps

- `import mcp.server.fastmcp` → `ModuleNotFoundError: No module named 'mcp.server.fastmcp'.
  This is mcp 2.x, where FastMCP was renamed to MCPServer (from mcp.server.mcpserver import
  MCPServer) and other APIs changed; see the migration guide …` — that message ships inside
  the package (*verified*).
- `mcp.server.auth.tokens` — absent (*verified*). `mcp.server.auth.provider` is the live module
  (`TokenVerifier`, `AccessToken`, `ProviderTokenVerifier` at `:367`).
- `lowlevel.Server` has `streamable_http_app` but **not** `run_sse_async` / `run_stdio_async` /
  `sse_app` (*verified* via `hasattr` → `False`). `MCPServer` still has `run_sse_async`,
  `run_stdio_async`, `sse_app`, `run(...)` and `custom_route` — that is the legacy serving path;
  do not build on it.
- Warn-but-don't-fail (`MCPDeprecationWarning`, "as of 2026-07-28", `lowlevel/server.py:396-420`):
  the `logging` capability, the `roots` capability, client-to-server progress; plus
  `AuthSettings.validate_token_resource` left unset while `resource_server_url` is set.
- **The one that bites our `core/errors.py`:** an unhandled exception in a handler becomes
  `isError=True` with the message **swallowed** — the client sees only
  `"Error executing tool <name>"` while the original is logged as `UnexpectedToolError`
  (`tools/base.py:151-161`, *verified*). So our `Rejected` must be converted. The three
  verified options:

  | Handler behaviour | What the client sees |
  |---|---|
  | `return {"error": {"code": "LEVEL_REQUIRED", "message": "need L2", "legal": []}}` (annotated `dict[str, object]`) | `isError=False`, `structured_content` intact — matches docs/06 |
  | `raise ToolError("LEVEL_REQUIRED: need L2")` (`mcp.server.mcpserver.exceptions`) | `isError=True`, text `'Error executing tool raise_toolerror: LEVEL_REQUIRED: need L2'` |
  | `raise MCPError(-32001, "LEVEL_REQUIRED", {"legal": [...]})` (`mcp.shared.exceptions`, `__init__(code, message, data=None)`) | JSON-RPC error; client raises `MCPError` |
  | raise anything else — our `Rejected` (verified with a stand-in of the same name), or `RuntimeError` | `isError=True`, text `'Error executing tool <name>'` — detail lost |

---

## 6. What this means for our code

`backend/kabanai/main.py` does not exist yet, so the §3 skeleton is literally its shape:
`BoardVerifier` over `modules/actors/repo.py:146 find_token` (+ `core/tokens.py hash_token`),
`AuthSettings` with the two URLs, `streamable_http_app(stateless_http=True, json_response=True)`,
a FastAPI lifespan running `mgr.run()`, the mount, and the 19 tools from
`docs/06-mcp-api.md` registered in a loop via `add_tool` (names exactly as in that table).

The one design decision to settle now: how the actor reaches a handler — `get_access_token()`
in each tool, or `Annotated[Actor, Resolve(...)]` (cleaner for a service layer shared with REST,
and it makes in-process unit tests meaningful).

Verification probes live in `/tmp/mcp_probe/` (`e2e.py`: mounting variants, bad/absent token,
transport-security trap, in-process client; `e2e2.py`: actor visibility, error/return semantics,
raw-header matrix) — they can be turned into `tests/test_mcp_transport.py`. The investigation
touched nothing in the repo (the SDK was only read); this document is the one file added, at
the author's request. It is deliberately **unnumbered** so it does not read as part of the
`01`–`10` design series, and it has no `docs/ru/` counterpart. It stays
unmirrored on purpose: the mirrored set is the numbered series plus the README,
listed file by file in `docs/ru/TRANSLATION.md`, and a mirror is opened as its own
card, never added from a coding branch.
