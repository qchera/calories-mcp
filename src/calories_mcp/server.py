"""MCP server entry point: the `MCPServer` named "calories-mcp".

`calories-mcp` runs it over stdio; `calories-mcp --http` serves it over Streamable HTTP behind a
bearer token (`calories_mcp.remote`). `build_server()` migrates the database once and registers
every tool from `calories_mcp.tools` through `add_tool`, which requires its annotations
explicitly (no default).

Errors: a tool raises `calories_mcp.errors.CaloriesError` for a failure the model or the user
can act on, and its message reaches the model as a tool error. Any other exception is a crash:
the SDK shows the model only "Error executing tool <name>".

Logging goes to stderr only: stdout is the MCP protocol channel, and anything printed there
breaks the client connection. `MCPServer()` itself configures the root logger with a stderr
handler; never `print`.
"""

import argparse
from collections.abc import Callable
from contextlib import closing
from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from calories_mcp import db, tools

SERVER_NAME = "calories-mcp"
INSTRUCTIONS = (
    "Personal calorie tracker: the owner's food library and diary with kcal, protein, fat and "
    "carbs per item and per day. To log a meal: find_food for each item (library first, then "
    "Open Food Facts and USDA); save_food a missing "
    "one only after the owner confirms it (find_food's description says how); then log all "
    "items in one call. For a home-cooked dish: find_recipe, then log it by portions or by "
    "grams of the cooked dish (save_recipe it first if missing); cooked again with a "
    "different weight or number of portions, update_recipe it. Unknown nutrients are null, "
    "never 0. Dates are Kyiv dates."
)

# Tool annotations. Every tool passes one to `add_tool` explicitly: there is no default, so a
# write or delete tool cannot be advertised as read-only by omission. Edits that overwrite values
# the owner asked to change are not destructive here (owner decision D9): they can be repeated
# with another value. Only deletion is destructive (DELETES_LOCAL_DB, destructive_hint=True).

# Reads the local database only.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
# Reads the local database, and Open Food Facts and USDA FoodData Central (outside services)
# when nothing is found.
READ_ONLY_OPEN_WORLD = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, open_world_hint=True
)
# Adds rows to the local database, not destructive.
WRITES_LOCAL_DB = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
# Edits local rows to the values the owner asked for; repeating the call changes nothing more.
EDITS_LOCAL_DB = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
# Deletes local rows (the old values are gone); repeating the call changes nothing more.
DELETES_LOCAL_DB = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)

# (function, annotations, description) of every tool, in the order they are listed.
TOOLS = (
    (
        tools.find_food,
        READ_ONLY_OPEN_WORLD,
        (
            "Find foods in the owner's library by name/brand/alias words (case-insensitive) or by "
            "exact barcode. Returns up to 10 foods with per-100 g kcal/protein/fat/carbs, "
            "serving_g and verified. Call it before log for every item. Only when foods is "
            "empty, it searches outside: Open Food Facts (packaged products: the barcode; if "
            "that finds nothing and a query is given, the name) into off_results, and, for a "
            "query, USDA FoodData Central (generic foods like cooked rice; no barcodes) into "
            "usda_results; up to 10 each (name, brand, barcode, per_100g, serving_g, source, "
            "source_ref; no id). They are NOT saved: show them to the owner and save_food the "
            "one they confirm with its barcode, source (off or usda) and source_ref. A value "
            "missing or impossible is null: ask the owner for it from the label; no results: "
            "ask for the label values. A source that fails or hits its rate limit (OFF: 10 "
            "searches and 15 barcode reads a minute) is named in note while the other's "
            "results are still shown; every source asked failing is an error: enter values "
            "from the label."
        ),
    ),
    (
        tools.save_food,
        WRITES_LOCAL_DB,
        (
            "Save a new food to the library, nutrients per 100 g (null if unknown). Only after the "
            "owner has confirmed the values (e.g. read from a label photo). Add aliases the owner "
            "uses for it. Returns the saved food for the owner to check. A barcode already saved "
            "is an error naming that food."
        ),
    ),
    (
        tools.update_food,
        EDITS_LOCAL_DB,
        (
            "Correct a library food: pass only the fields to change, plus aliases to add/remove. "
            "Past diary entries keep their logged values."
        ),
    ),
    (
        tools.find_recipe,
        READ_ONLY,
        (
            "Find the owner's recipes by name words (case-insensitive); no query lists all (up "
            "to 50, by name). Each recipe has portions, cooked_weight_g, ingredients with their "
            "kcal/protein/fat/carbs, totals for the whole pot, per_portion and per_100g of the "
            "cooked dish. A nutrient unknown in any ingredient is null in totals/per_portion/"
            "per_100g (unknown, never 0). An empty list means the recipe isn't saved yet."
        ),
    ),
    (
        tools.save_recipe,
        WRITES_LOCAL_DB,
        (
            "Save a home-cooked dish: name, ingredients (library food_id + raw grams in the "
            "whole pot, each food once), and portions and/or cooked_weight_g (at least one), "
            "so it can be logged by portion or by grams of the cooked dish. Returns the recipe "
            "with its nutrients (a nutrient unknown in any ingredient is null, never 0). A "
            "name already used is an error naming that recipe."
        ),
    ),
    (
        tools.update_recipe,
        EDITS_LOCAL_DB,
        (
            "Change a recipe: pass only the fields to change; items replaces the whole "
            "ingredient list. Use it when the dish is cooked again with a different "
            "cooked_weight_g or portions. Past diary entries keep their logged values."
        ),
    ),
    (
        tools.log,
        WRITES_LOCAL_DB,
        (
            "Log eaten foods and recipes at once (no draft): items of food_id with grams, or "
            "servings for a food with serving_g; or recipe_id with portions (recipe has "
            "portions) or grams of the cooked dish (recipe has cooked_weight_g). date defaults to today (Kyiv); a past date gets the current "
            "time of day. Returns the entries with their kcal/protein/fat/carbs and the day's "
            "totals. Fix mistakes with edit_entry or delete_entry."
        ),
    ),
    (
        tools.edit_entry,
        EDITS_LOCAL_DB,
        (
            "Correct a diary entry: new grams, or new portions for a recipe entry logged in "
            "portions (its nutrients scale proportionally; grams and portions don't convert "
            "into each other) and/or move it "
            "to another date, keeping its time of day; moved to today, a time later than now "
            "becomes now. Returns the entry and that day's totals."
        ),
    ),
    (
        tools.delete_entry,
        DELETES_LOCAL_DB,
        ("Delete a diary entry by id. Returns what was deleted and the day's totals."),
    ),
    (
        tools.get_day,
        READ_ONLY,
        (
            "A day's diary (default today, Kyiv): entries with time, name, grams (or portions for "
            "a recipe logged in portions), kcal/protein/fat/carbs, and totals. totals.incomplete counts entries with some nutrient unknown "
            "(their unknown values are left out of the sums; a nutrient unknown on every entry "
            "has a null total, not 0)."
        ),
    ),
    (
        tools.get_week,
        READ_ONLY,
        (
            "Totals for each of the 7 days ending at end_date (default today, Kyiv) and averages "
            "over the days that have entries; a nutrient's average is over the days where its "
            "total is known (null if none), and average.days_incomplete counts days with some "
            "nutrient unknown."
        ),
    ),
)


def add_tool(
    server: MCPServer,
    fn: Callable[..., Any],
    *,
    annotations: ToolAnnotations,
    **kwargs: Any,
) -> None:
    """Register `fn` on `server` with the given `annotations` (required, no default).

    Every other `MCPServer.add_tool` option (description, title, structured_output, meta, ...)
    passes through unchanged.
    """
    server.add_tool(fn, annotations=annotations, **kwargs)


def build_server() -> MCPServer:
    """The "calories-mcp" server with every tool registered, on a migrated database."""
    with closing(db.connect()) as conn:
        db.migrate(conn)
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)
    for fn, annotations, description in TOOLS:
        add_tool(server, fn, annotations=annotations, description=description)
    return server


def main(argv: list[str] | None = None) -> None:
    """Run the MCP server: over stdio by default, over Streamable HTTP with `--http`."""
    parser = argparse.ArgumentParser(prog="calories-mcp", description="Calorie tracker MCP server")
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve over Streamable HTTP at /mcp with bearer auth (CALORIES_MCP_TOKEN)",
    )
    args = parser.parse_args(argv)
    if args.http:
        from calories_mcp import remote

        remote.run()
    else:
        build_server().run("stdio")
