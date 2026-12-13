"""Remote HTTP mode: bearer auth, /health, startup checks, the token command and the logs.

Runs the real ASGI app in-process through starlette's TestClient (no network; a temporary
database from `conftest.tmp_db`). The token is synthetic.
"""

import asyncio
import logging

import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from calories_mcp import remote, server

# Synthetic: 43 characters, like `secrets.token_urlsafe(32)`.
TOKEN = "synthetic-test-token-0123456789-abcdefghijk"
WRONG_TOKEN = "wrong-token-0123456789-abcdefghijklmnopqrs"
PROTOCOL = "2025-06-18"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in (remote.TOKEN_ENV, remote.HOST_ENV, remote.PORT_ENV):
        monkeypatch.delenv(name, raising=False)


def rpc(method, params=None, request_id=1):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


INITIALIZE = rpc(
    "initialize",
    {
        "protocolVersion": PROTOCOL,
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
)
TOOLS_LIST = rpc("tools/list", request_id=2)
GET_DAY = rpc("tools/call", {"name": "get_day", "arguments": {"date": "2026-12-13"}}, 3)


@pytest.fixture
def client():
    with TestClient(remote.build_app(TOKEN)) as test_client:
        yield test_client


def bearer(token=TOKEN):
    return {**MCP_HEADERS, "Authorization": f"Bearer {token}", "MCP-Protocol-Version": PROTOCOL}


def post_mcp(client, message, headers=None):
    return client.post("/mcp", json=message, headers=headers if headers is not None else bearer())


# --- bearer auth ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        MCP_HEADERS,
        bearer(WRONG_TOKEN),
        bearer(TOKEN[:-1]),
        bearer(""),
        {**MCP_HEADERS, "Authorization": f"Basic {TOKEN}"},
        {**MCP_HEADERS, "Authorization": TOKEN},
        {**MCP_HEADERS, "Authorization": f"Bearer {TOKEN} extra"},
    ],
    ids=["missing", "wrong", "prefix", "empty", "basic-scheme", "no-scheme", "trailing"],
)
def test_mcp_without_the_right_bearer_token_is_401(client, headers):
    response = post_mcp(client, TOOLS_LIST, headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"error": "unauthorized"}
    assert TOKEN not in response.text


def test_get_on_mcp_and_unknown_paths_without_a_token_are_401(client):
    assert client.get("/mcp").status_code == 401
    assert client.get("/anything").status_code == 401
    assert client.post("/health").status_code == 401


def test_bearer_scheme_is_case_insensitive(client):
    headers = {**bearer(), "Authorization": f"bearer {TOKEN}"}

    assert post_mcp(client, INITIALIZE, headers).status_code == 200


def test_health_needs_no_token_and_returns_only_status(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# --- MCP over HTTP -------------------------------------------------------------------------


def test_initialize_with_the_token(client):
    response = post_mcp(client, INITIALIZE)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["result"]["serverInfo"]["name"] == "calories-mcp"


def test_initialize_accepts_a_non_localhost_host_header(client):
    # The Funnel name the request arrives with: DNS-rebinding protection is off.
    response = post_mcp(client, INITIALIZE, {**bearer(), "Host": "calories-mcp.tail0000.ts.net"})

    assert response.status_code == 200


def test_tools_list_over_http_has_every_tool(client):
    response = post_mcp(client, TOOLS_LIST)

    assert response.status_code == 200
    names = [tool["name"] for tool in response.json()["result"]["tools"]]
    assert sorted(names) == sorted(fn.__name__ for fn, _, _ in server.TOOLS)


def test_tools_call_over_http_reads_the_database(client):
    response = post_mcp(client, GET_DAY)

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["entries"] == []


# --- startup checks ------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "x" * 31], ids=["unset", "empty", "short"])
def test_startup_refuses_a_missing_or_short_token(monkeypatch, capsys, value):
    if value is not None:
        monkeypatch.setenv(remote.TOKEN_ENV, value)
    monkeypatch.setattr(remote, "_serve", lambda *args: pytest.fail("must not serve"))

    with pytest.raises(SystemExit) as exit_info:
        remote.run()

    assert exit_info.value.code != 0
    captured = capsys.readouterr()
    assert "CALORIES_MCP_TOKEN" in captured.err
    assert "32" in captured.err
    assert captured.out == ""
    if value:
        assert value not in captured.err


def test_load_token_accepts_32_characters(monkeypatch):
    monkeypatch.setenv(remote.TOKEN_ENV, "y" * 32)

    assert remote.load_token() == "y" * 32


# An env_file line `CALORIES_MCP_TOKEN=<token> ` or a pasted newline: the value is padded, but
# h11 strips header-value whitespace, so the padded token could never be presented.
PADDED_TOKENS = [f"{TOKEN} ", f" {TOKEN}", f"\n{TOKEN}\n", f"\t {TOKEN} \r\n"]


@pytest.mark.parametrize("value", PADDED_TOKENS, ids=["trailing", "leading", "newlines", "mixed"])
def test_load_token_strips_whitespace_at_both_ends(monkeypatch, value):
    monkeypatch.setenv(remote.TOKEN_ENV, value)

    assert remote.load_token() == TOKEN


def test_a_padded_token_still_lets_the_stripped_token_through(monkeypatch):
    monkeypatch.setenv(remote.TOKEN_ENV, f" {TOKEN} \n")

    with TestClient(remote.build_app(remote.load_token())) as test_client:
        response = post_mcp(test_client, INITIALIZE, bearer(TOKEN))

    assert response.status_code == 200


def test_the_length_check_applies_to_the_stripped_token(monkeypatch):
    monkeypatch.setenv(remote.TOKEN_ENV, "   " + "x" * 31 + "   ")

    with pytest.raises(remote.ConfigError, match=remote.TOKEN_ENV):
        remote.load_token()


# Each is at least 32 characters, so only the character check can refuse it. None of them can
# be sent in an Authorization header as is: every request would get 401 with no reason given.
UNUSABLE_TOKENS = [
    "a" * 20 + "“" + "b" * 20,  # A smart quote.
    "a" * 20 + "токен" + "b" * 20,  # Cyrillic.
    "a" * 20 + " " + "b" * 20,  # Inner space.
    "a" * 20 + "\t" + "b" * 20,  # Inner tab.
    "a" * 20 + "\x7f" + "b" * 20,  # DEL: ASCII, not printable.
]
UNUSABLE_IDS = ["smart-quote", "cyrillic", "inner-space", "inner-tab", "del"]


@pytest.mark.parametrize("value", UNUSABLE_TOKENS, ids=UNUSABLE_IDS)
def test_load_token_refuses_a_token_that_is_not_printable_ascii(monkeypatch, value):
    monkeypatch.setenv(remote.TOKEN_ENV, value)

    with pytest.raises(remote.ConfigError) as error_info:
        remote.load_token()

    message = str(error_info.value)
    assert remote.TOKEN_ENV in message
    assert "printable ASCII" in message
    assert "calories-mcp-token" in message
    assert value not in message
    assert "a" * 20 not in message and "b" * 20 not in message


@pytest.mark.parametrize("value", UNUSABLE_TOKENS, ids=UNUSABLE_IDS)
def test_startup_refuses_a_token_that_is_not_printable_ascii(monkeypatch, capsys, value):
    monkeypatch.setenv(remote.TOKEN_ENV, value)
    monkeypatch.setattr(remote, "_serve", lambda *args: pytest.fail("must not serve"))

    with pytest.raises(SystemExit) as exit_info:
        remote.run()

    assert exit_info.value.code == 2
    captured = capsys.readouterr()
    assert remote.TOKEN_ENV in captured.err
    assert value not in captured.err
    assert "a" * 20 not in captured.err
    assert captured.out == ""


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, ("127.0.0.1", 8000)),
        ({"CALORIES_MCP_HOST": "0.0.0.0", "CALORIES_MCP_PORT": "9123"}, ("0.0.0.0", 9123)),
    ],
)
def test_bind_address_from_env(monkeypatch, env, expected):
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert remote.bind_address() == expected


@pytest.mark.parametrize("port", ["abc", "0", "70000"])
def test_bad_port_refuses_to_start(monkeypatch, capsys, port):
    monkeypatch.setenv(remote.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(remote.PORT_ENV, port)

    with pytest.raises(SystemExit):
        remote.run()

    err = capsys.readouterr().err
    assert "CALORIES_MCP_PORT" in err
    assert TOKEN not in err


def test_run_serves_on_the_configured_address(monkeypatch):
    monkeypatch.setenv(remote.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(remote.PORT_ENV, "8765")
    served = {}

    def fake_serve(app, host, port):
        served.update(app=app, host=host, port=port)

    monkeypatch.setattr(remote, "_serve", fake_serve)

    remote.run()

    assert served["host"] == "127.0.0.1"
    assert served["port"] == 8765
    assert isinstance(served["app"], remote.BearerAuth)


def test_main_dispatches_on_the_http_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(remote, "run", lambda: seen.append("http"))
    monkeypatch.setattr(server.MCPServer, "run", lambda self, transport: seen.append(transport))

    server.main(["--http"])
    server.main([])

    assert seen == ["http", "stdio"]


def test_token_command_prints_a_fresh_long_token(capsys):
    remote.token_main()
    out1 = capsys.readouterr().out
    remote.token_main()
    out2 = capsys.readouterr().out

    for out in (out1, out2):  # one line, nothing else
        assert out.endswith("\n")
        assert out.count("\n") == 1
    assert len(out1.strip()) >= 32
    assert out1.strip() != out2.strip()


# --- the token never reaches the logs ------------------------------------------------------


def test_token_is_never_logged(client, caplog):
    caplog.set_level(logging.DEBUG)

    post_mcp(client, TOOLS_LIST, bearer(WRONG_TOKEN))
    post_mcp(client, TOOLS_LIST, MCP_HEADERS)
    assert post_mcp(client, INITIALIZE).status_code == 200
    assert post_mcp(client, GET_DAY).status_code == 200

    assert caplog.records  # something was logged, so the check below means something
    assert TOKEN not in caplog.text
    assert WRONG_TOKEN not in caplog.text
    assert "authorization" not in caplog.text.lower()


# --- non-HTTP ASGI scopes ------------------------------------------------------------------


class RecordingApp:
    """Inner ASGI app: records scope types; accepts websockets; runs the lifespan protocol."""

    def __init__(self):
        self.scopes = []

    async def __call__(self, scope, receive, send):
        self.scopes.append(scope["type"])
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": "hello"})
            await send({"type": "websocket.close", "code": 1000})
        else:
            await JSONResponse({"inner": True})(scope, receive, send)


@pytest.fixture
def wrapped():
    inner = RecordingApp()
    with TestClient(remote.BearerAuth(inner, TOKEN)) as test_client:
        yield inner, test_client


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": f"Bearer {WRONG_TOKEN}"}],
    ids=["missing", "wrong"],
)
def test_websocket_without_the_token_is_closed_with_1008(wrapped, headers):
    inner, test_client = wrapped
    with (
        pytest.raises(WebSocketDisconnect) as caught,
        test_client.websocket_connect("/mcp", headers=headers),
    ):
        pass

    assert caught.value.code == 1008
    assert "websocket" not in inner.scopes


def test_websocket_with_the_token_reaches_the_app(wrapped):
    inner, test_client = wrapped
    with test_client.websocket_connect("/mcp", headers=AUTH) as ws:
        assert ws.receive_text() == "hello"

    assert "websocket" in inner.scopes


def test_lifespan_passes_through_and_http_is_unchanged(wrapped):
    inner, test_client = wrapped
    assert inner.scopes == ["lifespan"]
    assert test_client.get("/mcp").status_code == 401
    allowed = test_client.get("/mcp", headers=AUTH)

    assert allowed.status_code == 200
    assert allowed.json() == {"inner": True}
    assert inner.scopes == ["lifespan", "http"]


def test_unknown_scope_type_does_not_reach_the_app(wrapped):
    inner, _ = wrapped

    async def never(*args):
        raise AssertionError("must not be called")

    asyncio.run(remote.BearerAuth(inner, TOKEN)({"type": "custom"}, never, never))

    assert inner.scopes == ["lifespan"]  # only the fixture's TestClient startup
