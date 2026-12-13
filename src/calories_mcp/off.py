"""Open Food Facts (OFF) client; with `usda`, the only modules that go to the network.

`find_food` calls it only when the library has no match (D2). A product found here is never
saved: the model saves the one the owner picks with `save_food(..., source="off",
source_ref=code)`.

- Barcode: `GET /api/v2/product/{code}`; search by name: the legacy full-text
  `GET /cgi/search.pl` (full-text search is not in the v2 API, and Search-a-licious at
  search.openfoodfacts.org returned HTTP 500 on 13.12.2026).
- User-Agent is the generic `calories-mcp/<version>` (`external.USER_AGENT`), never personal
  contacts.
- OFF limits per IP: 10 searches and 15 product reads per minute. `external.RateLimiter` keeps
  us under them in-process; over the limit is a `CaloriesError` at once, not a wait.
- Timeouts, network errors, 5xx (OFF answers 503 when overloaded) and unreadable answers are a
  `CaloriesError` asking to try later or enter the values from the label. No retry: a 503 is
  OFF's own global rate limit, and a retry would count against ours.
- A nutrient missing, non-numeric or outside the input bounds (`library.NUTRIENT_RANGES`,
  e.g. crowd data with 4240 kcal per 100 g) is `None`, so `save_food` is never fed an
  impossible number; the same for `serving_g` outside `library.SERVING_G`.
"""

import time
from collections.abc import Callable
from typing import Any

import httpx2

from calories_mcp.errors import CaloriesError
from calories_mcp.external import TIMEOUT_S, USER_AGENT, RateLimiter, number, text
from calories_mcp.library import MACROS, NUTRIENT_RANGES, SERVING_G, round1
from calories_mcp.text import normalize_barcode

BASE_URL = "https://world.openfoodfacts.org"
SERVICE = "Open Food Facts"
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


def product_out(product: dict[str, Any]) -> dict[str, Any]:
    """An OFF product as returned to the model: like a library food, without `id`, with
    `source` "off" and `source_ref` = OFF's code, both in `normalize_barcode()`'s canonical
    form. A barcode lookup (`OffClient.product`) replaces `barcode` with the requested code."""
    nutriments = product.get("nutriments")
    if not isinstance(nutriments, dict):
        nutriments = {}
    unit = product.get("serving_quantity_unit")
    serving = (
        None if unit not in (None, "g") else number(product.get("serving_quantity"), SERVING_G)
    )
    code = normalize_barcode(text(product.get("code")))
    return {
        "name": text(product.get("product_name")),
        "brand": text(product.get("brands")),
        "barcode": code,
        "per_100g": {
            field: round1(number(nutriments.get(NUTRIMENT_KEYS[field]), NUTRIENT_RANGES[field]))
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
        self.searches = RateLimiter(SEARCHES_PER_MINUTE, "searches", service=SERVICE, clock=clock)
        self.product_reads = RateLimiter(
            PRODUCT_READS_PER_MINUTE, "product reads", service=SERVICE, clock=clock
        )

    def find(self, query: str | None, barcode: str | None) -> list[dict[str, Any]]:
        """OFF candidates, by the library's rule (`library.find_food`): the product with
        `barcode` first; when the barcode finds nothing (or isn't a code) and a query is
        given, a search by name."""
        barcode = normalize_barcode(barcode)
        if barcode is not None:
            found = self.product(barcode)
            if found is not None or query is None:
                return [] if found is None else [found]
        if query is None or not query.strip():
            raise CaloriesError("Give a query (food name) or a barcode")
        return self.search(query)

    def product(self, barcode: str) -> dict[str, Any] | None:
        """The product with this barcode (`normalize_barcode()`: digit groups and hyphens
        allowed); None when OFF doesn't have it or it is not a barcode (digits only; then
        without a request).

        Its `barcode` is the requested code, not OFF's `code`: OFF rewrites some codes (a
        14-digit code with a leading 0 comes back as 13 digits), and the library must hold
        what the owner types, so the next lookup typed the same way finds it. OFF's `code`
        stays in `source_ref`, its id at OFF."""
        barcode = normalize_barcode(barcode) or ""
        if not (barcode.isascii() and barcode.isdigit()):
            return None
        self.product_reads.acquire()
        response = self._get(f"/api/v2/product/{barcode}", {"fields": FIELDS})
        if response.status_code == 404:
            return None
        data = _json(response)
        if data is None or data.get("status") != 1 or not isinstance(data.get("product"), dict):
            return None
        return {**product_out(data["product"]), "barcode": barcode}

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
        data = _json(self._get("/cgi/search.pl", params))
        products = data.get("products") if data else None
        if not isinstance(products, list):
            return []
        return [product_out(p) for p in products[:SEARCH_LIMIT] if isinstance(p, dict)]

    def _get(self, path: str, params: dict[str, Any]) -> httpx2.Response:
        """The answer; a timeout, network error or 5xx is a `CaloriesError`."""
        try:
            response = self._http.get(path, params=params)
        except httpx2.TimeoutException:
            raise CaloriesError(
                UNAVAILABLE.format(reason=f"no answer in {TIMEOUT_S:g} s")
            ) from None
        except httpx2.HTTPError as error:
            raise CaloriesError(UNAVAILABLE.format(reason=type(error).__name__)) from None
        if response.status_code >= 500:
            raise CaloriesError(UNAVAILABLE.format(reason=f"HTTP {response.status_code}"))
        return response


def _json(response: httpx2.Response) -> dict[str, Any] | None:
    """The JSON object of a 200 answer; another status is a `CaloriesError`."""
    if response.status_code != 200:
        raise CaloriesError(f"Open Food Facts answered HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise CaloriesError(UNAVAILABLE.format(reason="unreadable answer")) from None
    return data if isinstance(data, dict) else None


# The process-wide client: one set of rate limiters for every tool call. Tests replace it.
CLIENT = OffClient()
