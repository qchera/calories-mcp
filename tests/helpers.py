"""Shared test constants and helpers (imported as `helpers`: pytest puts `tests/` on the path)."""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import httpx2
from mcp import Client
from mcp.server import MCPServer
from mcp.types import CallToolResult

from calories_mcp import diary, library, off
from calories_mcp.diary import LogItem

# 10:00 in Kyiv (UTC+2 in December).
NOW = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)
TODAY = date(2026, 12, 13)


def log(conn, *items, day=None, now=NOW):
    """`diary.log` with items given as dicts, at `NOW` by default."""
    return diary.log(conn, [LogItem(**item) for item in items], day, now)


def save_food(conn, name="гранола axa", **fields):
    """`library.save_food` of a label food; `fields` override the default values."""
    values = {"kcal": 437.0, "protein": 9.5, "fat": 18.0, "carbs": 58.0, "source": "label"}
    return library.save_food(conn, name=name, **{**values, **fields})


def call(mcp: MCPServer, name: str, arguments: dict) -> CallToolResult:
    """One tool call through the in-process `mcp.Client`: the result the model would see."""

    async def run() -> CallToolResult:
        async with Client(mcp) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(run())


def result_text(result: CallToolResult) -> str:
    return " ".join(block.text for block in result.content)


FIXTURES = Path(__file__).parent / "fixtures" / "off"


def off_fixture(name: str) -> str:
    """The text of a recorded-shape Open Food Facts answer in `tests/fixtures/off/`."""
    return (FIXTURES / name).read_text(encoding="utf-8")


class OffStub:
    """A `httpx2.MockTransport` handler that answers every request with one fixture and
    records the requests it got."""

    def __init__(self, fixture: str | None = None, status: int = 200, error=None):
        self.fixture = fixture
        self.status = status
        self.error = error
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return httpx2.Response(self.status, text=off_fixture(self.fixture) if self.fixture else "")


Handler = Callable[[httpx2.Request], httpx2.Response]


def off_client(handler: Handler, clock: Callable[[], float] = time.monotonic) -> off.OffClient:
    """An Open Food Facts client whose requests go to `handler` (fresh rate limiters)."""
    return off.OffClient(transport=httpx2.MockTransport(handler), clock=clock)


def install_off(monkeypatch, handler: Handler, clock=time.monotonic) -> off.OffClient:
    """Make an `off_client(handler)` the process-wide client that `find_food` uses. The only
    way tests replace it: conftest installs a failing one for every test."""
    client = off_client(handler, clock)
    monkeypatch.setattr(off, "CLIENT", client)
    return client
