"""Remote mode (D4, D12): the "calories-mcp" server over Streamable HTTP, behind a bearer token.

`calories-mcp --http` serves MCP at `/mcp` on CALORIES_MCP_HOST:CALORIES_MCP_PORT (default
127.0.0.1:8000). Every request needs `Authorization: Bearer <CALORIES_MCP_TOKEN>`, except
`GET /health`. The tools are the same as over stdio, on the same database (`CALORIES_MCP_DB`).

SDK pieces (mcp 2.3.0, `mcp/server/mcpserver/server.py`, `docs/run/deploy.md`):
- `MCPServer.streamable_http_app(...)` builds the Starlette app; its lifespan runs the session
  manager, so the app is served as is, wrapped by `BearerAuth` (not mounted, which would skip
  that lifespan).
- `stateless_http=True`: no in-memory `Mcp-Session-Id` sessions. A restart or a proxy reconnect
  then never ends in "404 Session not found", and no tool needs the server-to-client back
  channel (sampling, elicitation, progress).
- `json_response=True`: each POST gets one JSON body instead of an SSE stream; nothing here
  streams, and plain JSON passes any proxy unbuffered.
- DNS-rebinding protection off (`TransportSecuritySettings(enable_dns_rebinding_protection=
  False)`): behind Tailscale Funnel the Host header is the public name, which the SDK's
  localhost default rejects with 421. The bearer token is what stops a rebound web page: it
  cannot know the token.
- `MCPServer.custom_route` adds the unauthenticated `/health`.

Logs go to stderr through the root logger (`log_config=None` stops uvicorn from installing its
own handlers, whose access log writes to stdout). Neither the token nor the Authorization header
is ever logged: uvicorn's access log has only the request line and status.
"""

import hmac
import os
import secrets
import sys

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette import status
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from calories_mcp.server import build_server

TOKEN_ENV = "CALORIES_MCP_TOKEN"
HOST_ENV = "CALORIES_MCP_HOST"
PORT_ENV = "CALORIES_MCP_PORT"
MIN_TOKEN_LENGTH = 32
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MCP_PATH = "/mcp"
HEALTH_PATH = "/health"


class ConfigError(Exception):
    """HTTP mode cannot start; the message names the env var, never its value."""


def load_token() -> str:
    """CALORIES_MCP_TOKEN without whitespace at either end; ConfigError unless it then has at
    least MIN_TOKEN_LENGTH characters, all printable ASCII but space ('!'..'~').

    Stripped like USDA_FDC_API_KEY (D11): a trailing space in an env_file must not turn into a
    token no client can send, since h11 strips header-value whitespace. Anything else outside
    '!'..'~' (a smart quote, Cyrillic, an inner space) can't be presented as `Bearer <token>`
    either, so startup is refused instead of every request getting a 401 with no reason given.
    Neither message contains the value."""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if len(token) < MIN_TOKEN_LENGTH:
        raise ConfigError(
            f"{TOKEN_ENV} is not set or too short: it needs at least {MIN_TOKEN_LENGTH} "
            "characters. Generate one with `uv run calories-mcp-token` and set it in the environment."
        )
    if not all("!" <= char <= "~" for char in token):
        raise ConfigError(
            f"{TOKEN_ENV} must be printable ASCII with no spaces (no smart quotes, no Cyrillic). "
            "Generate one with `uv run calories-mcp-token` and set it in the environment."
        )
    return token


def bind_address() -> tuple[str, int]:
    """(host, port) from CALORIES_MCP_HOST / CALORIES_MCP_PORT; ConfigError for a bad port."""
    host = os.environ.get(HOST_ENV) or DEFAULT_HOST
    raw = os.environ.get(PORT_ENV)
    message = f"{PORT_ENV} must be a port number from 1 to 65535."
    try:
        port = DEFAULT_PORT if not raw else int(raw)
    except ValueError:
        raise ConfigError(message) from None
    if not 1 <= port <= 65535:
        raise ConfigError(message)
    return host, port


class BearerAuth:
    """ASGI middleware: every HTTP request but `GET /health` needs the bearer token.

    A missing, malformed or wrong token gets 401 with a JSON body and `WWW-Authenticate:
    Bearer`, nothing else. The comparison is constant-time (`hmac.compare_digest`). A websocket
    without the token is closed with code 1008 (policy violation) before it reaches the app.
    Lifespan events pass through, so the SDK's session manager still starts; any other scope
    type is dropped.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            if kind == "lifespan":
                await self.app(scope, receive, send)
            return
        if self._is_health(scope) or self._has_token(scope):
            await self.app(scope, receive, send)
        elif kind == "http":
            response = JSONResponse(
                {"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )
            await response(scope, receive, send)
        else:
            await WebSocketClose(code=status.WS_1008_POLICY_VIOLATION)(scope, receive, send)

    @staticmethod
    def _is_health(scope: Scope) -> bool:
        return (
            scope["type"] == "http"
            and scope["path"] == HEALTH_PATH
            and scope["method"] in ("GET", "HEAD")
        )

    def _has_token(self, scope: Scope) -> bool:
        values = [value for name, value in scope["headers"] if name == b"authorization"]
        if len(values) != 1:
            return False
        scheme, _, presented = values[0].partition(b" ")
        if scheme.lower() != b"bearer":
            return False
        return hmac.compare_digest(presented, self._token)


async def health(request: Request) -> Response:
    """Uptime check: no auth, no database read, no data."""
    return JSONResponse({"status": "ok"})


def build_app(token: str) -> ASGIApp:
    """The HTTP server's ASGI app: the MCP server at /mcp, /health, bearer auth."""
    server = build_server()
    server.custom_route(HEALTH_PATH, methods=["GET"])(health)
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return BearerAuth(app, token)


def _serve(app: ASGIApp, host: str, port: int) -> None:
    # `log_config=None`: see the module docstring.
    uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_config=None)).run()


def run() -> None:
    """`calories-mcp --http`: check the config, then serve. Exits 2 with a message on stderr."""
    try:
        token = load_token()
        host, port = bind_address()
    except ConfigError as error:
        print(f"calories-mcp: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    _serve(build_app(token), host, port)


def token_main() -> None:
    """`calories-mcp-token`: print a fresh random token for CALORIES_MCP_TOKEN."""
    print(secrets.token_urlsafe(32))
