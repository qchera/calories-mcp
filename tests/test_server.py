"""MCP server wiring: name, tool list, annotations and error mapping (no network, no DB).

Tool calls go through the in-process `mcp.Client`, so each test sees the `CallToolResult`
the model would see, not an exception from `MCPServer.call_tool`.
"""

import asyncio

import pytest
from mcp import Client
from mcp.server import MCPServer
from mcp.types import CallToolResult

from calories_mcp import server
from calories_mcp.errors import CaloriesError


def list_tools(mcp: MCPServer):
    return asyncio.run(mcp.list_tools())


def call(mcp: MCPServer, name: str, arguments: dict) -> CallToolResult:
    async def run() -> CallToolResult:
        async with Client(mcp) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(run())


def result_text(result: CallToolResult) -> str:
    return " ".join(block.text for block in result.content)


def echo(text: str) -> str:
    """A throwaway sync tool for wiring tests."""
    if text == "bad":
        raise CaloriesError("No such food in the library")
    if text == "crash":
        raise RuntimeError("internal detail")
    return text


async def echo_async(text: str) -> str:
    """The same tool as `async def`: the case a sync error wrapper would break."""
    return echo(text)


@pytest.fixture
def echo_server():
    """A server with `echo` and `echo_async` registered via `add_tool`; kwargs go to `add_tool`."""

    def make(annotations=server.READ_ONLY, **kwargs) -> MCPServer:
        mcp = MCPServer("test")
        server.add_tool(mcp, echo, annotations=annotations, description="Echo text.", **kwargs)
        server.add_tool(mcp, echo_async, annotations=annotations, **kwargs)
        return mcp

    return make


def test_server_name():
    assert server.build_server().name == "calories-mcp"


def test_server_has_no_tools():
    assert list_tools(server.build_server()) == []


def test_add_tool_applies_read_only_annotations(echo_server):
    tool, async_tool = list_tools(echo_server())

    assert tool.name == "echo"
    assert tool.description == "Echo text."
    assert tool.annotations == async_tool.annotations == server.READ_ONLY


def test_add_tool_requires_annotations():
    """No default: a write or delete tool must not be advertised as read-only by omission."""
    with pytest.raises(TypeError):
        server.add_tool(MCPServer("test"), echo, description="Echo text.")


def test_add_tool_applies_write_annotations(echo_server):
    tools = list_tools(echo_server(annotations=server.WRITES_LOCAL_DB))

    assert [tool.annotations for tool in tools] == [server.WRITES_LOCAL_DB] * 2


@pytest.mark.parametrize("name", ["echo", "echo_async"])
def test_tool_returns_its_result(echo_server, name):
    result = call(echo_server(), name, {"text": "hi"})

    assert not result.is_error
    assert result_text(result) == "hi"


@pytest.mark.parametrize("name", ["echo", "echo_async"])
def test_calories_error_message_reaches_the_model(echo_server, name):
    result = call(echo_server(), name, {"text": "bad"})

    assert result.is_error
    assert result_text(result).endswith("No such food in the library")


def test_other_errors_hide_their_text(echo_server):
    """The SDK contract we rely on: a crash reaches the model as a generic message only."""
    result = call(echo_server(), "echo", {"text": "crash"})

    assert result.is_error
    assert result_text(result) == "Error executing tool echo"
