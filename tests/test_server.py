"""MCP server wiring: name, tool list, annotations, error mapping and end-to-end tool calls
(no network; a temporary database from `conftest.tmp_db`).

Tool calls go through the in-process `mcp.Client`, so each test sees the `CallToolResult`
the model would see, not an exception from `MCPServer.call_tool`.
"""

import asyncio
import json
from contextlib import closing

import pytest
from mcp import Client
from mcp.server import MCPServer
from mcp.types import CallToolResult

from calories_mcp import db, server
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


TOOL_ANNOTATIONS = {
    "find_food": server.READ_ONLY,
    "save_food": server.WRITES_LOCAL_DB,
    "update_food": server.EDITS_LOCAL_DB,
    "log": server.WRITES_LOCAL_DB,
    "edit_entry": server.EDITS_LOCAL_DB,
    "delete_entry": server.DELETES_LOCAL_DB,
    "get_day": server.READ_ONLY,
    "get_week": server.READ_ONLY,
}


def test_server_registers_every_tool_with_its_annotations():
    tools = list_tools(server.build_server())

    assert {tool.name: tool.annotations for tool in tools} == TOOL_ANNOTATIONS
    assert all(tool.description for tool in tools)


def test_read_tools_are_read_only_and_only_delete_is_destructive():
    """Edits are not destructive (owner decision D9): no confirmation prompt per correction."""
    by_name = {tool.name: tool.annotations for tool in list_tools(server.build_server())}

    for name in ("find_food", "get_day", "get_week"):
        assert by_name[name].read_only_hint is True
    for name in set(by_name) - {"find_food", "get_day", "get_week"}:
        assert by_name[name].read_only_hint is False
    assert by_name["delete_entry"].destructive_hint is True
    assert by_name["delete_entry"].idempotent_hint is True
    for name in set(by_name) - {"delete_entry"}:
        assert by_name[name].destructive_hint is False
    for name in ("update_food", "edit_entry"):
        assert by_name[name].idempotent_hint is True


def test_build_server_migrates_the_database(tmp_db):
    server.build_server()

    with closing(db.connect(tmp_db)) as conn:
        assert db.schema_version(conn) == len(db.migrations())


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


def call_many(mcp: MCPServer, calls: list[tuple[str, dict]]) -> list[CallToolResult]:
    async def run() -> list[CallToolResult]:
        async with Client(mcp) as client:
            return [await client.call_tool(name, arguments) for name, arguments in calls]

    return asyncio.run(run())


def payload(result: CallToolResult) -> dict:
    assert not result.is_error, result_text(result)
    assert result.structured_content == json.loads(result_text(result))
    return result.structured_content


def test_save_find_log_and_get_day_end_to_end():
    mcp = server.build_server()
    saved = payload(
        call(
            mcp,
            "save_food",
            {
                "name": "гранола axa",
                "kcal": 437,
                "protein": 9.5,
                "fat": 18,
                "carbs": 58,
                "source": "label",
                "aliases": ["Гранола"],
            },
        )
    )

    found, logged, day = call_many(
        mcp,
        [
            ("find_food", {"query": "Гранола"}),
            ("log", {"items": [{"food_id": saved["id"], "grams": 50}]}),
            ("get_day", {}),
        ],
    )

    assert [food["id"] for food in payload(found)["foods"]] == [saved["id"]]
    entry = payload(logged)["logged"][0]
    assert (entry["name"], entry["grams"], entry["kcal"]) == ("гранола axa", 50, 218.5)
    day = payload(day)
    assert [e["id"] for e in day["entries"]] == [entry["id"]]
    assert day["totals"]["kcal"] == 218.5


def test_edit_delete_and_week_end_to_end():
    mcp = server.build_server()
    food = payload(
        call(
            mcp,
            "save_food",
            {
                "name": "йогурт",
                "kcal": 60,
                "protein": None,
                "fat": 2,
                "carbs": 6,
                "source": "label",
            },
        )
    )
    entry = payload(call(mcp, "log", {"items": [{"food_id": food["id"], "grams": 100}]}))["logged"][
        0
    ]

    edited, week, deleted, day = call_many(
        mcp,
        [
            ("edit_entry", {"entry_id": entry["id"], "grams": 150}),
            ("get_week", {}),
            ("delete_entry", {"entry_id": entry["id"]}),
            ("get_day", {"date": "today"}),
        ],
    )

    assert payload(edited)["entry"]["kcal"] == 90
    assert payload(edited)["day"]["totals"]["incomplete"] == 1
    assert payload(week)["average"] == {
        "days_with_entries": 1,
        "days_incomplete": 1,
        "kcal": 90,
        "protein": None,  # Unknown on the only entry: no average, not 0.
        "fat": 3,
        "carbs": 9,
    }
    assert payload(deleted)["deleted"]["id"] == entry["id"]
    assert payload(day)["entries"] == []


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("log", {"items": [{"food_id": 99, "grams": 10}]}, "No food with id 99"),
        ("get_day", {"date": "2026-02-30"}, "Invalid date"),
        ("delete_entry", {"entry_id": 5}, "No diary entry with id 5"),
        ("find_food", {}, "Give a query"),
    ],
)
def test_domain_errors_reach_the_model(name, arguments, message):
    result = call(server.build_server(), name, arguments)

    assert result.is_error
    assert message in result_text(result)


def test_invalid_arguments_are_a_tool_error():
    result = call(server.build_server(), "log", {"items": [{"food_id": 1}]})

    assert result.is_error
    assert "exactly one of grams or servings" in result_text(result)
