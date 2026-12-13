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
    "find_food": server.READ_ONLY_OPEN_WORLD,
    "save_food": server.WRITES_LOCAL_DB,
    "update_food": server.EDITS_LOCAL_DB,
    "find_recipe": server.READ_ONLY,
    "save_recipe": server.WRITES_LOCAL_DB,
    "update_recipe": server.EDITS_LOCAL_DB,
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

    read_only = {"find_food", "find_recipe", "get_day", "get_week"}
    for name in read_only:
        assert by_name[name].read_only_hint is True
    for name in set(by_name) - read_only:
        assert by_name[name].read_only_hint is False
    assert by_name["delete_entry"].destructive_hint is True
    assert by_name["delete_entry"].idempotent_hint is True
    for name in set(by_name) - {"delete_entry"}:
        assert by_name[name].destructive_hint is False
    for name in ("update_food", "update_recipe", "edit_entry"):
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


def save_food_args(
    name: str, kcal: float, protein: float | None, fat: float, carbs: float, **extra
) -> dict:
    """`save_food` arguments for a label food; `extra` adds optional ones (aliases, ...)."""
    return {
        "name": name,
        "kcal": kcal,
        "protein": protein,
        "fat": fat,
        "carbs": carbs,
        "source": "label",
        **extra,
    }


def test_save_find_log_and_get_day_end_to_end():
    mcp = server.build_server()
    saved = payload(
        call(mcp, "save_food", save_food_args("гранола axa", 437, 9.5, 18, 58, aliases=["Гранола"]))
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
    food = payload(call(mcp, "save_food", save_food_args("йогурт", 60, None, 2, 6)))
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
        (
            "save_recipe",
            {"name": "Борщ", "items": [{"food_id": 99, "grams": 1}], "portions": 1},
            "No food with id 99",
        ),
        ("save_recipe", {"name": "Борщ", "items": [{"food_id": 1, "grams": 1}]}, "Give portions"),
        ("update_recipe", {"recipe_id": 5, "portions": 2}, "No recipe with id 5"),
        ("log", {"items": [{"recipe_id": 5, "portions": 1}]}, "No recipe with id 5"),
        ("log", {"items": [{"recipe_id": 5, "servings": 1}]}, "servings are for a food"),
        ("log", {"items": [{"food_id": 1, "recipe_id": 5, "grams": 1}]}, "exactly one of food_id"),
    ],
)
def test_domain_errors_reach_the_model(name, arguments, message):
    """Food 1 exists, so a recipe error is about the recipe, not a missing ingredient."""
    mcp = server.build_server()
    payload(call(mcp, "save_food", save_food_args("Капеліні", 359, 12.5, 2, 71)))

    result = call(mcp, name, arguments)

    assert result.is_error
    assert message in result_text(result)


def test_invalid_arguments_are_a_tool_error():
    result = call(server.build_server(), "log", {"items": [{"food_id": 1}]})

    assert result.is_error
    assert "exactly one of grams or servings" in result_text(result)


def test_recipe_save_find_log_update_end_to_end():
    mcp = server.build_server()
    capellini, mince = (
        payload(call(mcp, "save_food", save_food_args(*food)))["id"]
        for food in (("Капеліні Barilla", 359, 12.5, 2, 71), ("Курячий фарш", 143, 17.4, 8.1, 0))
    )
    recipe = payload(
        call(
            mcp,
            "save_recipe",
            {
                "name": "Капеліні з фаршем",
                "items": [{"food_id": capellini, "grams": 500}, {"food_id": mince, "grams": 400}],
                "portions": 2,
            },
        )
    )

    found, logged, updated, by_grams, edited = call_many(
        mcp,
        [
            ("find_recipe", {"query": "капеліні"}),
            ("log", {"items": [{"recipe_id": recipe["id"], "portions": 0.5}]}),
            ("update_recipe", {"recipe_id": recipe["id"], "cooked_weight_g": 1350}),
            ("log", {"items": [{"recipe_id": recipe["id"], "grams": 300}]}),
            ("edit_entry", {"entry_id": 1, "portions": 1}),
        ],
    )

    assert recipe["totals"]["kcal"] == 2367
    assert [r["id"] for r in payload(found)["recipes"]] == [recipe["id"]]
    entry = payload(logged)["logged"][0]
    assert (entry["name"], entry["portions"], entry["kcal"]) == ("Капеліні з фаршем", 0.5, 591.8)
    assert payload(updated)["cooked_weight_g"] == 1350
    assert payload(by_grams)["logged"][0]["kcal"] == 526
    assert payload(edited)["entry"]["kcal"] == 1183.5
    assert payload(edited)["day"]["totals"]["kcal"] == 1183.5 + 526


def test_duplicate_recipe_name_reaches_the_model():
    mcp = server.build_server()
    food = payload(call(mcp, "save_food", save_food_args("Буряк", 43, 1.6, 0.2, 9.6)))["id"]
    arguments = {"items": [{"food_id": food, "grams": 300}], "portions": 4}
    first = payload(call(mcp, "save_recipe", {"name": "Борщ", **arguments}))

    result = call(mcp, "save_recipe", {"name": "борщ", **arguments})

    assert result.is_error
    assert f'Recipe {first["id"]} "Борщ" already has this name' in result_text(result)


def db_state(tmp_db) -> dict:
    """Everything a rejected call could have written: row counts and the amounts of row 1."""
    with closing(db.connect(tmp_db)) as conn:
        return {
            table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
            for table in ("foods", "recipes", "recipe_items", "entries")
        }


def seeded_server() -> MCPServer:
    """A server over the temporary database with food 1 (serving 40 g), recipe 1
    (2 portions, 1000 g cooked), entries 1 (grams) and 2 (portions)."""
    mcp = server.build_server()
    food_args = save_food_args("Капеліні", 359, 12.5, 2, 71, serving_g=40)
    food = payload(call(mcp, "save_food", food_args))["id"]
    recipe = {
        "name": "Капеліні",
        "items": [{"food_id": food, "grams": 500}],
        "portions": 2,
        "cooked_weight_g": 1000,
    }
    recipe_id = payload(call(mcp, "save_recipe", recipe))["id"]
    for item in ({"food_id": food, "grams": 100}, {"recipe_id": recipe_id, "portions": 1}):
        payload(call(mcp, "log", {"items": [item]}))
    return mcp


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("log", {"items": [{"recipe_id": 1, "portions": "Infinity"}]}),
        ("log", {"items": [{"recipe_id": 1, "grams": "Infinity"}]}),
        ("log", {"items": [{"food_id": 1, "grams": "Infinity"}]}),
        ("log", {"items": [{"food_id": 1, "servings": "Infinity"}]}),
        ("log", {"items": [{"food_id": 1, "grams": "NaN"}]}),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": 1}], "portions": "Infinity"},
        ),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": "Infinity"}], "portions": 1},
        ),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": 1}], "cooked_weight_g": "Infinity"},
        ),
        ("update_recipe", {"recipe_id": 1, "portions": "Infinity"}),
        ("update_recipe", {"recipe_id": 1, "cooked_weight_g": "NaN"}),
        ("save_food", save_food_args("Сіль", "Infinity", 0, 0, 0)),
        ("save_food", save_food_args("Сіль", 0, 0, 0, 0, serving_g="Infinity")),
        ("update_food", {"food_id": 1, "protein": "Infinity"}),
        ("update_food", {"food_id": 1, "serving_g": "NaN"}),
        ("edit_entry", {"entry_id": 1, "grams": "Infinity"}),
        ("edit_entry", {"entry_id": 2, "portions": "Infinity"}),
    ],
)
def test_infinite_or_nan_amounts_are_a_tool_error_and_write_nothing(tmp_db, name, arguments):
    """Lax mode turns "Infinity" into inf, which passes gt=0 and the database CHECKs and
    makes totals inf (not valid JSON); NaN already fails gt=0 and is a regression guard.
    Food 1 (serving 40 g), recipe 1 (2 portions, 1000 g cooked), entries 1 (grams) and
    2 (portions) exist, so every call would succeed with a finite amount."""
    mcp = seeded_server()
    before = db_state(tmp_db)

    result = call(mcp, name, arguments)

    assert result.is_error, result_text(result)
    assert db_state(tmp_db) == before
    assert payload(call(mcp, "get_day", {}))["totals"]["kcal"] == 359 + 897.5


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("log", {"items": [{"food_id": 1, "grams": 1e308}]}),
        ("log", {"items": [{"food_id": 1, "grams": 10000.1}]}),
        ("log", {"items": [{"food_id": 1, "servings": 101}]}),
        ("log", {"items": [{"recipe_id": 1, "grams": 1e308}]}),
        ("log", {"items": [{"recipe_id": 1, "portions": 1e308}]}),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": 1}], "portions": 1e-308},
        ),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": 1}], "portions": 0.09},
        ),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": 1e308}], "portions": 1},
        ),
        (
            "save_recipe",
            {"name": "Пиріг", "items": [{"food_id": 1, "grams": 1}], "cooked_weight_g": 0.5},
        ),
        ("update_recipe", {"recipe_id": 1, "portions": 101}),
        ("update_recipe", {"recipe_id": 1, "cooked_weight_g": 100001}),
        ("save_food", save_food_args("Сіль", 1e308, 0, 0, 0)),
        ("save_food", save_food_args("Сіль", 1000.1, 0, 0, 0)),
        ("save_food", save_food_args("Сіль", 0, 100.1, 0, 0)),
        ("save_food", save_food_args("Сіль", 0, 0, 0, 0, serving_g=5001)),
        ("update_food", {"food_id": 1, "carbs": 101}),
        ("edit_entry", {"entry_id": 1, "grams": 1e308}),
        ("edit_entry", {"entry_id": 2, "portions": 1e308}),
    ],
)
def test_out_of_range_amounts_are_a_tool_error_and_write_nothing(tmp_db, name, arguments):
    """Code review (medium): finite but huge inputs overflowed to inf in computed values
    (1e308 g of pasta twice -> day total Infinity, invalid JSON; portions=1e-308 -> inf
    per_portion). Inputs now have domain bounds, see `library` ranges."""
    mcp = seeded_server()
    before = db_state(tmp_db)

    result = call(mcp, name, arguments)

    assert result.is_error, result_text(result)
    assert db_state(tmp_db) == before


def test_range_bounds_show_in_the_tool_schemas():
    """The model sees the limits in the input schema, not only in an error after the call."""
    tools = {tool.name: tool.input_schema for tool in list_tools(server.build_server())}
    save_food = tools["save_food"]["properties"]
    kcal = next(t for t in save_food["kcal"]["anyOf"] if t.get("type") == "number")

    assert (kcal["minimum"], kcal["maximum"]) == (0, 1000)
    assert json.dumps(tools["log"]).count('"maximum": 10000') >= 1
    portions = tools["save_recipe"]["properties"]["portions"]["anyOf"][0]
    assert (portions["minimum"], portions["maximum"]) == (0.1, 100)


def test_pure_fat_at_902_kcal_is_saved_through_the_tool(tmp_db):
    """Code review (medium, round 3): lard / tallow / cod liver oil are 902 kcal per 100 g."""
    mcp = seeded_server()

    result = call(mcp, "save_food", save_food_args("Смалець", 902, 0, 100, 0))

    assert not result.is_error, result_text(result)
    assert payload(result)["per_100g"]["kcal"] == 902


def test_boundary_amounts_are_accepted(tmp_db):
    mcp = seeded_server()
    food = payload(call(mcp, "save_food", save_food_args("Олія", 1000, 0, 100, 0, serving_g=5000)))
    recipe = {
        "name": "Олія на ложку",
        "items": [{"food_id": food["id"], "grams": 10000}],
        "portions": 0.1,
        "cooked_weight_g": 100000,
    }
    recipe_id = payload(call(mcp, "save_recipe", recipe))["id"]
    items = [
        {"food_id": food["id"], "grams": 10000},
        {"food_id": food["id"], "servings": 100},
        {"recipe_id": recipe_id, "portions": 100},
    ]

    logged = payload(call(mcp, "log", {"items": items}))["logged"]

    assert [entry["kcal"] for entry in logged[:1]] == [100000]
    assert all(entry["kcal"] > 0 for entry in logged)
