"""USDA FoodData Central (FDC) client: generic foods by name (rice, chicken breast, oats).

`find_food` calls it next to Open Food Facts when the library has no match and a query is
given (D2, D11). A food found here is never saved: the model saves the one the owner picks
with `save_food(..., source="usda", source_ref=fdc_id)`.

- Search only: `GET /fdc/v1/foods/search` with `dataType` Foundation, SR Legacy and Survey
  (FNDDS) — values per 100 g. Branded foods are left to Open Food Facts; no barcode lookup.
- The api.data.gov key comes from `USDA_FDC_API_KEY` (D11); without it the client is not
  configured and `find_food` skips USDA. The key goes in the `X-Api-Key` header, never in the
  URL: httpx2 logs every request URL at INFO to stderr, and an error must never show the key.
- api.data.gov allows 1,000 requests an hour per key; `external.RateLimiter` keeps us under
  it in-process (over the limit is a `CaloriesError` at once). 429 and 403 are reported too.
- Timeouts, network errors, 5xx and unreadable answers are a `CaloriesError` asking to try
  later or enter the values from the label; no retry.
- Energy: nutrient 1008 (Energy, kcal); Foundation foods often have only the Atwater energies,
  2048 (specific factors) then 2047 (general factors). Protein 1003, fat 1004, carbs 1005 (by
  difference). A nutrient missing, in another unit or outside the input bounds is `None`.
"""

import os
import time
from collections.abc import Callable
from typing import Any

import httpx2

from calories_mcp.errors import CaloriesError
from calories_mcp.external import TIMEOUT_S, USER_AGENT, RateLimiter, number, text
from calories_mcp.library import MACROS, NUTRIENT_RANGES, round1

BASE_URL = "https://api.nal.usda.gov"
SEARCH_PATH = "/fdc/v1/foods/search"
KEY_ENV = "USDA_FDC_API_KEY"
SERVICE = "USDA FoodData Central"
SEARCH_LIMIT = 10  # Results per search.
REQUESTS_PER_HOUR = 1000  # api.data.gov's default per key.
DATA_TYPES = ("Foundation", "SR Legacy", "Survey (FNDDS)")
# FDC nutrient ids of `library.MACROS`, in order of preference, and their unit.
NUTRIENT_IDS = {
    "kcal": (1008, 2048, 2047),
    "protein": (1003,),
    "fat": (1004,),
    "carbs": (1005,),
}
UNITS = {"kcal": "KCAL", "protein": "G", "fat": "G", "carbs": "G"}
UNAVAILABLE = f"{SERVICE} is unavailable ({{reason}}); try later or enter values from the label"
NOT_CONFIGURED = f"USDA isn't configured (no {KEY_ENV}), so it was not searched."


def _nutrients(food: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """The food's `foodNutrients` by `nutrientId` (entries that aren't objects are skipped)."""
    entries = food.get("foodNutrients")
    if not isinstance(entries, list):
        return {}
    return {
        entry["nutrientId"]: entry
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("nutrientId"), int)
    }


def _value(nutrients: dict[int, dict[str, Any]], field: str) -> float | None:
    """The first of the field's nutrient ids present in its unit, within the input bounds."""
    for nutrient_id in NUTRIENT_IDS[field]:
        entry = nutrients.get(nutrient_id)
        if entry is None:
            continue
        unit = entry.get("unitName")
        if not isinstance(unit, str) or unit.upper() != UNITS[field]:
            continue
        return number(entry.get("value"), NUTRIENT_RANGES[field])
    return None


def _fdc_id(value: Any) -> str | None:
    """A positive integer FDC id as text, else None (bool is not an id)."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return str(value)


def food_out(food: dict[str, Any]) -> dict[str, Any]:
    """An FDC search result as returned to the model: like a library food, without `id`,
    with `source` "usda" and `source_ref` = the FDC id as text; no barcode or serving."""
    nutrients = _nutrients(food)
    return {
        "name": text(food.get("description")),
        "brand": text(food.get("brandOwner")),
        "barcode": None,
        "per_100g": {field: round1(_value(nutrients, field)) for field in MACROS},
        "serving_g": None,
        "source": "usda",
        "source_ref": _fdc_id(food.get("fdcId")),
    }


class UsdaClient:
    """Search on USDA FoodData Central, with a timeout and a rate limit.

    `api_key` None or blank means not configured. `transport` is for tests
    (`httpx2.MockTransport`); `clock` drives the rate limiter.
    """

    def __init__(
        self,
        api_key: str | None,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.api_key = (api_key or "").strip() or None
        headers = {"User-Agent": USER_AGENT}
        if self.api_key is not None:
            headers["X-Api-Key"] = self.api_key
        self._http = httpx2.Client(
            base_url=BASE_URL, headers=headers, timeout=TIMEOUT_S, transport=transport
        )
        self.requests = RateLimiter(
            REQUESTS_PER_HOUR, "requests", service=SERVICE, per="hour", clock=clock
        )

    @property
    def configured(self) -> bool:
        return self.api_key is not None

    def search(self, query: str) -> list[dict[str, Any]]:
        """Up to `SEARCH_LIMIT` generic foods matching `query` (FDC's order)."""
        if not self.configured:
            raise CaloriesError(NOT_CONFIGURED)
        self.requests.acquire()
        params = {"query": query, "dataType": ",".join(DATA_TYPES), "pageSize": SEARCH_LIMIT}
        data = _json(self._get(params))
        foods = data.get("foods") if data else None
        if not isinstance(foods, list):
            return []
        return [food_out(food) for food in foods[:SEARCH_LIMIT] if isinstance(food, dict)]

    def _get(self, params: dict[str, Any]) -> httpx2.Response:
        """The answer; a timeout, network error or 5xx is a `CaloriesError`. No message here
        quotes the request or the exception text, so the key can't reach the model."""
        try:
            response = self._http.get(SEARCH_PATH, params=params)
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
    status = response.status_code
    if status == 403:
        raise CaloriesError(f"{SERVICE} refused the API key (HTTP 403): check {KEY_ENV}")
    if status == 429:
        raise CaloriesError(
            f"{SERVICE} rate limit reached (HTTP 429); try in an hour or enter values from "
            "the label"
        )
    if status != 200:
        raise CaloriesError(f"{SERVICE} answered HTTP {status}")
    try:
        data = response.json()
    except ValueError:
        raise CaloriesError(UNAVAILABLE.format(reason="unreadable answer")) from None
    return data if isinstance(data, dict) else None


def client_from_env() -> UsdaClient:
    """A client with the key from `USDA_FDC_API_KEY` (unset or blank: not configured)."""
    return UsdaClient(os.environ.get(KEY_ENV))


# The process-wide client: one rate limiter for every tool call. Tests replace it.
CLIENT = client_from_env()
