"""Shared test constants and helpers (imported as `helpers`: pytest puts `tests/` on the path)."""

from datetime import UTC, date, datetime

from calories_mcp import diary
from calories_mcp.diary import LogItem

# 10:00 in Kyiv (UTC+2 in December).
NOW = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)
TODAY = date(2026, 12, 13)


def log(conn, *items, day=None, now=NOW):
    """`diary.log` with items given as dicts, at `NOW` by default."""
    return diary.log(conn, [LogItem(**item) for item in items], day, now)
