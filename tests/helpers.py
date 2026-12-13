"""Shared test constants and helpers (imported as `helpers`: pytest puts `tests/` on the path)."""

from datetime import UTC, date, datetime
from pathlib import Path

import httpx2

from calories_mcp import diary, off
from calories_mcp.diary import LogItem

# 10:00 in Kyiv (UTC+2 in December).
NOW = datetime(2026, 12, 13, 8, 0, tzinfo=UTC)
TODAY = date(2026, 12, 13)


def log(conn, *items, day=None, now=NOW):
    """`diary.log` with items given as dicts, at `NOW` by default."""
    return diary.log(conn, [LogItem(**item) for item in items], day, now)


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


def install_off(monkeypatch, stub: OffStub, clock=None) -> off.OffClient:
    """Make `stub` the process-wide Open Food Facts transport (fresh rate limiters)."""
    kwargs = {} if clock is None else {"clock": clock}
    client = off.OffClient(transport=httpx2.MockTransport(stub), **kwargs)
    monkeypatch.setattr(off, "_client", client)
    return client
