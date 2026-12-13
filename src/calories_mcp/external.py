"""What the outside food sources share: Open Food Facts (`off`) and USDA FoodData Central
(`usda`) — the HTTP client setup (User-Agent, timeout), the request and answer checks with
their "unavailable" errors, an in-process rate limiter, the mapping of an outside value to a
number within the input bounds, and asking several sources in turn (`search_all`)."""

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any, Literal

import httpx2

from calories_mcp.errors import CaloriesError
from calories_mcp.library import Range, clean_text

# A generic client name, never the owner's contacts.
USER_AGENT = f"calories-mcp/{version('calories-mcp')}"
TIMEOUT_S = 10.0
Period = Literal["minute", "hour"]
PERIOD_S: dict[Period, float] = {"minute": 60.0, "hour": 3600.0}
ADVICE = "try later or enter values from the label"
UNAVAILABLE = "{service} is unavailable ({reason}); " + ADVICE


def http_client(
    base_url: str,
    transport: httpx2.BaseTransport | None,
    headers: dict[str, str] | None = None,
    timeout: float | httpx2.Timeout = TIMEOUT_S,
) -> httpx2.Client:
    """An HTTP client with the generic User-Agent and the timeout (`TIMEOUT_S` unless given);
    `transport` is for tests (`httpx2.MockTransport`), None means the network."""
    return httpx2.Client(
        base_url=base_url,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
        timeout=timeout,
        transport=transport,
    )


def get(http: httpx2.Client, path: str, params: dict[str, Any], service: str) -> httpx2.Response:
    """The answer; a timeout, network error or 5xx is a `CaloriesError` "unavailable". No
    message quotes the request or the exception text, so an API key or URL can't reach the
    model."""
    try:
        response = http.get(path, params=params)
    except httpx2.TimeoutException:
        reason = f"no answer in {TIMEOUT_S:g} s"
        raise CaloriesError(UNAVAILABLE.format(service=service, reason=reason)) from None
    except httpx2.HTTPError as error:
        reason = type(error).__name__
        raise CaloriesError(UNAVAILABLE.format(service=service, reason=reason)) from None
    if response.status_code >= 500:
        reason = f"HTTP {response.status_code}"
        raise CaloriesError(UNAVAILABLE.format(service=service, reason=reason))
    return response


def json_object(response: httpx2.Response, service: str) -> dict[str, Any] | None:
    """The JSON object of a 200 answer (None when it is JSON but not an object); another
    status is a `CaloriesError` "answered HTTP n", an unreadable body one "unavailable"."""
    if response.status_code != 200:
        raise CaloriesError(f"{service} answered HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        reason = "unreadable answer"
        raise CaloriesError(UNAVAILABLE.format(service=service, reason=reason)) from None
    return data if isinstance(data, dict) else None


class RateLimiter:
    """At most `limit` calls of `service` per `per` (a sliding minute or hour; a deque of call
    times).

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
        self.clock = clock
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self.clock()
            window_s = PERIOD_S[self.per]
            while self._calls and now - self._calls[0] >= window_s:
                self._calls.popleft()
            if len(self._calls) >= self.limit:
                wait = math.ceil(window_s - (now - self._calls[0]))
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


@dataclass(frozen=True)
class Source:
    """One outside source for `search_all`: the result key (e.g. "off_results"), the service
    name for notes, and the search to run."""

    key: str
    service: str
    search: Callable[[], list[dict[str, Any]]]


def search_all(sources: Sequence[Source]) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Ask each source in turn: its results by key (a failed one: empty), and a note for each
    failure naming the sources that answered. Every source failing is a `CaloriesError`: one
    error as it is; several joined, with "try later or enter values from the label" said once.
    """
    results: dict[str, list[dict[str, Any]]] = {}
    errors: list[CaloriesError] = []
    answered: list[str] = []
    for source in sources:
        try:
            results[source.key] = source.search()
        except CaloriesError as error:
            results[source.key] = []
            errors.append(error)
        else:
            answered.append(source.service)
    if not answered:
        if len(errors) == 1:
            raise errors[0]
        raise CaloriesError(_joined(errors)) from None
    notes = [f"Only {', '.join(answered)} answered: {error}." for error in errors]
    return results, notes


def _joined(errors: Sequence[CaloriesError]) -> str:
    """Several errors in one message, the shared advice said once, at the end."""
    suffix = "; " + ADVICE
    messages = [str(error).removesuffix(suffix) for error in errors]
    advised = any(str(error).endswith(suffix) for error in errors)
    return ". ".join(messages) + (suffix if advised else "")
