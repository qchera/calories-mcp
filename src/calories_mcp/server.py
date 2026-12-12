"""MCP server entry point: the `MCPServer` named "calories-mcp".

`calories-mcp` runs it over stdio. No tools are registered yet; later tasks add `ToolSpec`
entries to `TOOLS`, and `_register` wires each one with its annotations and error mapping.

Logging goes to stderr only: stdout is the MCP protocol channel, and anything printed there
breaks the client connection. `MCPServer()` itself configures the root logger with a stderr
handler; never `print`.
"""

import functools
from collections.abc import Callable
from typing import Any, NamedTuple

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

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


class CaloriesError(Exception):
    """A domain error the model or the user can act on; its message reaches the model."""


def _tool_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn domain errors into ToolError with a readable message.

    Anything else stays a crash: the SDK shows the model only "Error executing tool <name>".
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except CaloriesError as error:
            raise ToolError(str(error)) from error

    return wrapper


class ToolSpec(NamedTuple):
    fn: Callable[..., Any]
    description: str
    annotations: ToolAnnotations = READ_ONLY


TOOLS: tuple[ToolSpec, ...] = ()


def _register(server: MCPServer, spec: ToolSpec) -> None:
    """Register a tool: always behind `_tool_errors`, read-only unless its spec says not."""
    server.tool(description=spec.description, annotations=spec.annotations)(_tool_errors(spec.fn))


def build_server() -> MCPServer:
    """The "calories-mcp" server with every tool in `TOOLS`."""
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)
    for spec in TOOLS:
        _register(server, spec)
    return server


# The stdio server, built at import (tests call its tools directly).
mcp = build_server()


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run("stdio")
