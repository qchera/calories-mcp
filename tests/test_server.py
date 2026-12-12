"""MCP server wiring: name, tool list, annotations and error mapping (no network, no DB)."""

import asyncio

import pytest
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

from calories_mcp import server


def list_tools(mcp: MCPServer):
    return asyncio.run(mcp.list_tools())


def test_server_name():
    assert server.mcp.name == "calories-mcp"


def test_server_has_no_tools_yet():
    assert list_tools(server.mcp) == []
    assert list_tools(server.build_server()) == []


def _throwaway_server(spec: server.ToolSpec) -> MCPServer:
    mcp = MCPServer("test")
    server._register(mcp, spec)
    return mcp


def echo(text: str) -> str:
    """A throwaway tool for wiring tests."""
    if text == "bad":
        raise server.CaloriesError("No such food in the library")
    if text == "crash":
        raise RuntimeError("internal detail")
    return text


def test_register_defaults_to_read_only():
    mcp = _throwaway_server(server.ToolSpec(echo, "Echo text."))

    (tool,) = list_tools(mcp)
    assert tool.name == "echo"
    assert tool.description == "Echo text."
    assert tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.open_world_hint is False


def test_register_applies_write_annotations():
    mcp = _throwaway_server(server.ToolSpec(echo, "Echo text.", server.WRITES_LOCAL_DB))

    (tool,) = list_tools(mcp)
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.open_world_hint is False


def test_register_returns_the_tool_result():
    mcp = _throwaway_server(server.ToolSpec(echo, "Echo text."))

    result = asyncio.run(mcp.call_tool("echo", {"text": "hi"}))

    assert not result.is_error
    assert "hi" in str(result.content)


def test_calories_error_becomes_tool_error():
    mcp = _throwaway_server(server.ToolSpec(echo, "Echo text."))

    with pytest.raises(ToolError) as caught:
        asyncio.run(mcp.call_tool("echo", {"text": "bad"}))

    assert not isinstance(caught.value, UnexpectedToolError)
    assert str(caught.value).endswith("No such food in the library")


def test_other_errors_stay_unexpected():
    mcp = _throwaway_server(server.ToolSpec(echo, "Echo text."))

    with pytest.raises(UnexpectedToolError) as caught:
        asyncio.run(mcp.call_tool("echo", {"text": "crash"}))

    assert "internal detail" not in str(caught.value)
