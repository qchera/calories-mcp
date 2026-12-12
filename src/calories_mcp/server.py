"""MCP server entry point: the `MCPServer` named "calories-mcp".

`calories-mcp` runs it over stdio. No tools are registered yet; later tasks register each one
in `build_server()` through `add_tool`, which makes it read-only unless told otherwise.

Errors: a tool raises `CaloriesError` for a failure the model or the user can act on, and its
message reaches the model as a tool error. Any other exception is a crash: the SDK shows the
model only "Error executing tool <name>".

Logging goes to stderr only: stdout is the MCP protocol channel, and anything printed there
breaks the client connection. `MCPServer()` itself configures the root logger with a stderr
handler; never `print`.
"""

from collections.abc import Callable
from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from calories_mcp.errors import CaloriesError

# `CaloriesError` is re-exported: tools and tests may import it from here or from `errors`.
__all__ = [
    "INSTRUCTIONS",
    "READ_ONLY",
    "SERVER_NAME",
    "WRITES_LOCAL_DB",
    "CaloriesError",
    "add_tool",
    "build_server",
    "main",
]

SERVER_NAME = "calories-mcp"
INSTRUCTIONS = (
    "Personal calorie tracker: the owner's food library and diary with kcal, protein, fat and "
    "carbs per item and per day."
)

# Reads the local database only.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
# Changes the local database (adds or edits rows). Not destructive by default: a tool that
# deletes or overwrites data passes its own annotations with destructive_hint=True.
WRITES_LOCAL_DB = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


def add_tool(
    server: MCPServer,
    fn: Callable[..., Any],
    *,
    annotations: ToolAnnotations = READ_ONLY,
    **kwargs: Any,
) -> None:
    """Register `fn` on `server`, read-only unless `annotations` says otherwise.

    Every other `MCPServer.add_tool` option (description, title, structured_output, meta, ...)
    passes through unchanged.
    """
    server.add_tool(fn, annotations=annotations, **kwargs)


def build_server() -> MCPServer:
    """The "calories-mcp" server with every tool registered."""
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)
    # Tools are added here: add_tool(server, fn, description=...).
    return server


def main() -> None:
    """Run the MCP server over stdio."""
    build_server().run("stdio")
