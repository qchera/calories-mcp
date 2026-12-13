"""What the outside food sources share: Open Food Facts (`off`) and USDA FoodData Central
(`usda`) — the User-Agent, the timeout, an in-process rate limiter and the mapping of an
outside value to a number within the input bounds."""

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from importlib.metadata import version
from typing import Any, Literal

from calories_mcp.errors import CaloriesError
from calories_mcp.library import Range, clean_text

# A generic client name, never the owner's contacts.
USER_AGENT = f"calories-mcp/{version('calories-mcp')}"
TIMEOUT_S = 10.0
Period = Literal["minute", "hour"]
PERIOD_S: dict[Period, float] = {"minute": 60.0, "hour": 3600.0}


class RateLimiter:
    """At most `limit` calls of `service` in any `per` (minute or hour; a deque of call times).

    `acquire()` records a call, or raises `CaloriesError` without waiting when the limit is
    reached. Thread-safe: sync tools run on worker threads. `clock` is injectable for tests.
    """

    def __init__(
        self,
        limit: int,
        what: str,
        *,
        service: str,
        per: Period = "minute",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.what = what
        self.service = service
        self.per = per
        self.window_s = PERIOD_S[per]
        self.clock = clock
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self.clock()
            while self._calls and now - self._calls[0] >= self.window_s:
                self._calls.popleft()
            if len(self._calls) >= self.limit:
                wait = math.ceil(self.window_s - (now - self._calls[0]))
                raise CaloriesError(
                    f"{self.service} limit of {self.limit} {self.what} per {self.per} reached; "
                    f"try again in {wait} s or enter values from the label"
                )
            self._calls.append(now)


def number(value: Any, bounds: Range) -> float | None:
    """`value` as a float within `bounds`, else None (missing, text, bool, inf, NaN, out of
    bounds). OFF sometimes sends numbers as strings ("50")."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if not isinstance(value, int | float) or not bounds.contains(value):
        return None
    return float(value)


def text(value: Any) -> str | None:
    """Trimmed text, or None for missing, blank or not a string."""
    return clean_text(value) if isinstance(value, str) else None
