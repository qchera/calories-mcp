"""USDA FoodData Central (FDC) client: generic foods by name (rice, chicken breast, oats).

`find_food` calls it next to Open Food Facts when the library has no match and a query is
given (D2, D11). A food found here is never saved: the model saves the one the owner picks
with `save_food(..., source="usda", source_ref=fdc_id)`.

- Search only: `GET /fdc/v1/foods/search` with `dataType` Foundation, SR Legacy and Survey
  (FNDDS) — values per 100 g. Branded foods are left to Open Food Facts; no barcode lookup.
- The api.data.gov key comes from `USDA_FDC_API_KEY` (D11); without it, or with one that is
  not printable ASCII, `CLIENT` is None (not configured) and `find_food` skips USDA, its note
  saying which (`NO_CLIENT_NOTE`). The key goes in the `X-Api-Key` header, never in the
  URL: httpx2 logs every request URL at INFO to stderr, and an error must never show the key.
- api.data.gov allows 1,000 requests an hour per key; `external.RateLimiter` keeps us under
  it in-process (over the limit is a `CaloriesError` at once). 429 and 403 are reported too.
- Timeouts, network errors, 5xx and unreadable answers are a `CaloriesError` asking to try
  later or enter the values from the label; no retry.
- Energy: nutrient 1008 (Energy, kcal); Foundation foods often have only the Atwater energies,
  2048 (specific factors) then 2047 (general factors); an energy with no usable value (none, not
  a number, out of bounds) falls through to the next id. Protein 1003, fat 1004, carbs 1005 (by
  difference). A nutrient missing, in another unit or outside the input bounds is `None`.
"""

import os
import time
from collections.abc import Callable
from typing import Any

import httpx2

from calories_mcp.errors import CaloriesError
from calories_mcp.external import RateLimiter, get, http_client, json_object, number, text
from calories_mcp.library import MACROS, NUTRIENT_RANGES, round1

BASE_URL = "https://api.nal.usda.gov"
SEARCH_PATH = "/fdc/v1/foods/search"
KEY_ENV = "USDA_FDC_API_KEY"
SERVICE = "USDA FoodData Central"
SEARCH_LIMIT = 10  # Results per search.
REQUESTS_PER_HOUR = 1000  # api.data.gov's default per key.
DATA_TYPES = ("Foundation", "SR Legacy", "Survey (FNDDS)")
# The unit and FDC nutrient ids (in order of preference) of each of `library.MACROS`.
NUTRIENTS = {
    "kcal": ("KCAL", (1008, 2048, 2047)),
    "protein": ("G", (1003,)),
    "fat": ("G", (1004,)),
    "carbs": ("G", (1005,)),
}
NOT_CONFIGURED = f"USDA isn't configured (no {KEY_ENV}), so it was not searched."
UNUSABLE_KEY = (
    f"{KEY_ENV} is set but not a valid key (non-ASCII or control characters), so USDA was "
    "not searched."
)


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
    """The first of the field's nutrient ids in its unit with a number within the input
    bounds; an id with no value, a non-number or one out of bounds falls through to the next."""
    unit_name, nutrient_ids = NUTRIENTS[field]
    for nutrient_id in nutrient_ids:
        entry = nutrients.get(nutrient_id)
        if entry is None:
            continue
        unit = entry.get("unitName")
        if not isinstance(unit, str) or unit.upper() != unit_name:
            continue
        value = number(entry.get("value"), NUTRIENT_RANGES[field])
        if value is not None:
            return value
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

    `api_key` is required: no key means no client (`client_from_env()` returns None).
    `transport` is for tests (`httpx2.MockTransport`); `clock` drives the rate limiter.
    """

    def __init__(
        self,
        api_key: str,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http_client(BASE_URL, transport, {"X-Api-Key": api_key})
        self.requests = RateLimiter(
            REQUESTS_PER_HOUR, "requests", service=SERVICE, per="hour", clock=clock
        )

    def search(self, query: str) -> list[dict[str, Any]]:
        """Up to `SEARCH_LIMIT` generic foods matching `query` (FDC's order)."""
        self.requests.acquire()
        params = {"query": query, "dataType": ",".join(DATA_TYPES), "pageSize": SEARCH_LIMIT}
        data = _json(get(self._http, SEARCH_PATH, params, SERVICE))
        foods = data.get("foods") if data else None
        if not isinstance(foods, list):
            return []
        return [food_out(food) for food in foods[:SEARCH_LIMIT] if isinstance(food, dict)]


def _json(response: httpx2.Response) -> dict[str, Any] | None:
    """`external.json_object`, after USDA's own refusals: 403 (bad key) and 429 (rate limit)."""
    if response.status_code == 403:
        raise CaloriesError(f"{SERVICE} refused the API key (HTTP 403): check {KEY_ENV}")
    if response.status_code == 429:
        raise CaloriesError(
            f"{SERVICE} rate limit reached (HTTP 429); try in an hour or enter values from "
            "the label"
        )
    return json_object(response, SERVICE)


def _env_key() -> str:
    return os.environ.get(KEY_ENV, "").strip()


def client_from_env() -> UsdaClient | None:
    """A client with the key from `USDA_FDC_API_KEY`; None (not configured) when it is unset,
    blank or unusable: not printable ASCII (a smart quote, Cyrillic), which httpx2 can't put in
    a header, or anything else that stops the client being built. Runs at import, so a bad key
    must not stop the server from starting; nothing here logs or shows the key."""
    api_key = _env_key()
    if not (api_key.isascii() and api_key.isprintable()):
        return None
    try:
        return UsdaClient(api_key) if api_key else None
    except ValueError:  # Incl. UnicodeEncodeError; its text may quote the key: never shown.
        return None


def missing_note() -> str:
    """Why there is no client, for `find_food`'s note: no key, or a key that can't be used."""
    return UNUSABLE_KEY if _env_key() else NOT_CONFIGURED


# The process-wide client (None: not configured) — one rate limiter for every tool call — and
# the note saying why there is none. Tests replace both.
CLIENT = client_from_env()
NO_CLIENT_NOTE = missing_note()
