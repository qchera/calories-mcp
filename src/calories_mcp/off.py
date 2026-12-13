"""Open Food Facts (OFF) client: the only module that goes to the network.

`find_food` calls it only when the library has no match (D2). A product found here is never
saved: the model saves the one the owner picks with `save_food(..., source="off",
source_ref=code)`.

- Barcode: `GET /api/v2/product/{code}`; search by name: the legacy full-text
  `GET /cgi/search.pl` (full-text search is not in the v2 API, and Search-a-licious at
  search.openfoodfacts.org returned HTTP 500 on 13.12.2026).
- User-Agent is the generic `calories-mcp/<version>`, never personal contacts.
- OFF limits per IP: 10 searches and 15 product reads per minute. `RateLimiter` keeps us under
  them in-process; over the limit is a `CaloriesError` at once, not a wait.
- Timeouts, network errors, 5xx (OFF answers 503 when overloaded) and unreadable answers are a
  `CaloriesError` asking to try later or enter the values from the label. No retry: a 503 is
  OFF's own global rate limit, and a retry would count against ours.
- A nutrient missing, non-numeric or outside the input bounds (`library.NUTRIENT_RANGES`,
  e.g. crowd data with 4240 kcal per 100 g) is `None`, so `save_food` is never fed an
  impossible number; the same for `serving_g` outside `library.SERVING_G`.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from importlib.metadata import version
from typing import Any

import httpx2

from calories_mcp.errors import CaloriesError
from calories_mcp.library import MACROS, NUTRIENT_RANGES, SERVING_G, Range, round1

BASE_URL = "https://world.openfoodfacts.org"
USER_AGENT = f"calories-mcp/{version('calories-mcp')}"
TIMEOUT_S = 10.0
SEARCH_LIMIT = 10  # Results per search.
SEARCHES_PER_MINUTE = 10
PRODUCT_READS_PER_MINUTE = 15
FIELDS = "code,product_name,brands,nutriments,serving_quantity,serving_quantity_unit"
# OFF nutriments keys of `library.MACROS`, per 100 g.
NUTRIMENT_KEYS = {
    "kcal": "energy-kcal_100g",
    "protein": "proteins_100g",
    "fat": "fat_100g",
    "carbs": "carbohydrates_100g",
}
UNAVAILABLE = "Open Food Facts is unavailable ({reason}); try later or enter values from the label"


class RateLimiter:
    """At most `limit` calls in any `window_s` seconds (a deque of call times).

    `acquire()` records a call, or raises `CaloriesError` without waiting when the limit is
    reached. Thread-safe: sync tools run on worker threads. `clock` is injectable for tests.
    """

    def __init__(
        self,
        limit: int,
        what: str,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.what = what
        self.window_s = window_s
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
                    f"Open Food Facts limit of {self.limit} {self.what} per minute reached; "
                    f"try again in {wait} s or enter values from the label"
                )
            self._calls.append(now)


def _number(value: Any, bounds: Range) -> float | None:
    """`value` as a float within `bounds`, else None (missing, text, bool, inf, NaN, out of
    bounds). OFF sometimes sends numbers as strings ("50")."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if not isinstance(value, int | float) or not math.isfinite(value):
        return None
    try:
        bounds.check("value", value)
    except CaloriesError:
        return None
    return float(value)


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def product_out(product: dict[str, Any]) -> dict[str, Any]:
    """An OFF product as returned to the model: like a library food, without `id`, with
    `source` "off" and `source_ref` = barcode."""
    nutriments = product.get("nutriments")
    if not isinstance(nutriments, dict):
        nutriments = {}
    unit = product.get("serving_quantity_unit")
    serving = (
        None if unit not in (None, "g") else _number(product.get("serving_quantity"), SERVING_G)
    )
    code = _text(product.get("code"))
    return {
        "name": _text(product.get("product_name")),
        "brand": _text(product.get("brands")),
        "barcode": code,
        "per_100g": {
            field: round1(_number(nutriments.get(NUTRIMENT_KEYS[field]), NUTRIENT_RANGES[field]))
            for field in MACROS
        },
        "serving_g": round1(serving),
        "source": "off",
        "source_ref": code,
    }


class OffClient:
    """Product lookup and search on Open Food Facts, with timeouts and rate limits.

    `transport` is for tests (`httpx2.MockTransport`); `clock` drives the rate limiters.
    """

    def __init__(
        self,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = httpx2.Client(
            base_url=BASE_URL,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_S,
            transport=transport,
        )
        self.searches = RateLimiter(SEARCHES_PER_MINUTE, "searches", clock=clock)
        self.product_reads = RateLimiter(PRODUCT_READS_PER_MINUTE, "product reads", clock=clock)

    def product(self, barcode: str) -> list[dict[str, Any]]:
        """The product with this barcode as a one-item list; not in OFF, or not a barcode
        (digits only), is an empty list."""
        barcode = barcode.strip()
        if not (barcode.isascii() and barcode.isdigit()):
            return []
        self.product_reads.acquire()
        data = self._get(f"/api/v2/product/{barcode}", {"fields": FIELDS}, not_found_ok=True)
        if data is None or data.get("status") != 1 or not isinstance(data.get("product"), dict):
            return []
        return [product_out(data["product"])]

    def search(self, query: str) -> list[dict[str, Any]]:
        """Up to `SEARCH_LIMIT` products matching `query` (OFF's order)."""
        self.searches.acquire()
        params = {
            "search_terms": query,
            "search_simple": 1,
            "action": "process",
            "json": 1,
            "page_size": SEARCH_LIMIT,
            "fields": FIELDS,
        }
        data = self._get("/cgi/search.pl", params)
        products = data.get("products") if data else None
        if not isinstance(products, list):
            return []
        return [product_out(p) for p in products[:SEARCH_LIMIT] if isinstance(p, dict)]

    def _get(
        self, path: str, params: dict[str, Any], not_found_ok: bool = False
    ) -> dict[str, Any] | None:
        try:
            response = self._http.get(path, params=params)
        except httpx2.TimeoutException:
            raise CaloriesError(
                UNAVAILABLE.format(reason=f"no answer in {TIMEOUT_S:g} s")
            ) from None
        except httpx2.HTTPError as error:
            raise CaloriesError(UNAVAILABLE.format(reason=type(error).__name__)) from None
        if response.status_code == 404 and not_found_ok:
            return None
        if response.status_code >= 500:
            raise CaloriesError(UNAVAILABLE.format(reason=f"HTTP {response.status_code}"))
        if response.status_code != 200:
            raise CaloriesError(f"Open Food Facts answered HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise CaloriesError(UNAVAILABLE.format(reason="unreadable answer")) from None
        return data if isinstance(data, dict) else None


_client: OffClient | None = None
_client_lock = threading.Lock()


def client() -> OffClient:
    """The process-wide client (one set of rate limiters), created on first use."""
    global _client
    with _client_lock:
        if _client is None:
            _client = OffClient()
        return _client
