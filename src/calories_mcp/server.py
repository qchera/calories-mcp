"""MCP server entry point: the `MCPServer` named "calories-mcp".

`calories-mcp` runs it over stdio. `build_server()` migrates the database once and registers
every tool from `calories_mcp.tools` through `add_tool`, which requires its annotations
explicitly (no default).

Errors: a tool raises `calories_mcp.errors.CaloriesError` for a failure the model or the user
can act on, and its message reaches the model as a tool error. Any other exception is a crash:
the SDK shows the model only "Error executing tool <name>".

Logging goes to stderr only: stdout is the MCP protocol channel, and anything printed there
breaks the client connection. `MCPServer()` itself configures the root logger with a stderr
handler; never `print`.
"""

from collections.abc import Callable
from contextlib import closing
from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from calories_mcp import db, tools

SERVER_NAME = "calories-mcp"
INSTRUCTIONS = (
    "Personal calorie tracker: the owner's food library and diary with kcal, protein, fat and "
    "carbs per item and per day. To log a meal: find_food for each item; if a food is missing, "
    "save_food it after the owner confirms its per-100 g values (from the label); then log all "
    "items in one call. Unknown nutrients are null, never 0. Dates are Kyiv dates."
)

# Tool annotations. Every tool passes one to `add_tool` explicitly: there is no default, so a
# write or delete tool cannot be advertised as read-only by omission. Edits that overwrite values
# the owner asked to change are not destructive here (owner decision D9): they can be repeated
# with another value. Only deletion is destructive (DELETES_LOCAL_DB, destructive_hint=True).

# Reads the local database only.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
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
        READ_ONLY,
        (
            "Find foods in the owner's library by name/brand/alias words (case-insensitive) or by "
            "exact barcode. Returns up to 10 foods with per-100 g kcal/protein/fat/carbs, "
            "serving_g and verified; an empty list means the food isn't saved yet. Call it before "
            "log for every item."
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
        tools.log,
        WRITES_LOCAL_DB,
        (
            "Log eaten foods at once (no draft): items of food_id with grams, or servings for a "
            "food with serving_g. date defaults to today (Kyiv); a past date gets the current "
            "time of day. Returns the entries with their kcal/protein/fat/carbs and the day's "
            "totals. Fix mistakes with edit_entry or delete_entry."
        ),
    ),
    (
        tools.edit_entry,
        EDITS_LOCAL_DB,
        (
            "Correct a diary entry: new grams (its nutrients scale proportionally) and/or move it "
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
            "A day's diary (default today, Kyiv): entries with time, name, grams, kcal/protein/fat/"
            "carbs, and totals. totals.incomplete counts entries with some nutrient unknown "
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


def main() -> None:
    """Run the MCP server over stdio."""
    build_server().run("stdio")
