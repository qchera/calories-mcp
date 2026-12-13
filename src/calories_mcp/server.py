"""MCP server entry point: the `MCPServer` named "calories-mcp".

`calories-mcp` runs it over stdio. No tools are registered yet; later tasks register each one
in `build_server()` through `add_tool`, which requires its annotations explicitly (no default).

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
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

SERVER_NAME = "calories-mcp"
INSTRUCTIONS = (
    "Personal calorie tracker: the owner's food library and diary with kcal, protein, fat and "
    "carbs per item and per day."
)

# Tool annotations. Every tool passes one to `add_tool` explicitly: there is no default, so a
# write or delete tool cannot be advertised as read-only by omission. A tool that deletes or
# overwrites data passes its own annotations with destructive_hint=True.

# Reads the local database only.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
# Changes the local database (adds or edits rows), not destructive (see above for deleting tools).
WRITES_LOCAL_DB = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


class CaloriesError(ToolError):
    """A domain error the model or the user can act on; its message reaches the model.

    A `ToolError` subclass, so the SDK reports it as an `is_error` result with this message.
    """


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
    """The "calories-mcp" server with every tool registered."""
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)
    # Tools are added here: add_tool(server, fn, annotations=READ_ONLY, description=...).
    return server


def main() -> None:
    """Run the MCP server over stdio."""
    build_server().run("stdio")
