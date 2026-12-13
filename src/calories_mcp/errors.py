"""Errors shared by the server, the database layer, date parsing and the commands' env checks."""

from mcp.server.mcpserver.exceptions import ToolError


class CaloriesError(ToolError):
    """A domain error the model or the user can act on; its message reaches the model.

    A `ToolError` subclass, so the SDK reports it as an `is_error` result with this message.
    """


class ConfigError(Exception):
    """A command cannot start (remote mode, the bot); the message names the env var, never its
    value."""
