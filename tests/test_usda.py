"""USDA FoodData Central in `find_food`: the client, its mapping, the key, rate limit and
errors, on recorded-shape fixtures (`tests/fixtures/usda/`, trimmed from a live answer of
13.12.2026; ids 9000001+ are synthetic) through `httpx2.MockTransport`; no network
(`conftest.no_network`)."""

import logging
import re

import httpx2
import pytest
from helpers import (
    OffStub,
    UsdaStub,
    call,
    install_off,
    install_usda,
    result_text,
    save_food,
    usda_client,
)

from calories_mcp import external, server, tools, usda
from calories_mcp.errors import CaloriesError

KEY = "TESTKEY123"
RICE = {
    "name": "Rice, white, cooked, as ingredient",
    "brand": None,
    "barcode": None,
    "per_100g": {"kcal": 130, "protein": 2.5, "fat": 0.4, "carbs": 29.0},
    "serving_g": None,
    "source": "usda",
    "source_ref": "2710788",
}


class Clock:
    """A manual clock for `RateLimiter`."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def off_without_results(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"count": 0, "products": []})


# find_food: library, then Open Food Facts and USDA.


def test_rice_cooked_returns_per_100g_nutrients(conn, monkeypatch):
    """The backlog's done criterion: "rice cooked" gives kcal/protein/fat/carbs per 100 g."""
    install_off(monkeypatch, off_without_results)
    install_usda(monkeypatch, UsdaStub("search_results.json"))

    result = tools.find_food(query="rice cooked")

    assert result["foods"] == []
    assert result["usda_results"][0] == RICE
    assert result["off_results"] == []
    assert "NOT saved" in result["note"]
    assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 0


def test_library_hit_calls_neither_source(conn, monkeypatch):
    off_stub, usda_stub = OffStub("search_results.json"), UsdaStub("search_results.json")
    install_off(monkeypatch, off_stub)
    install_usda(monkeypatch, usda_stub)
    save_food(conn, name="Рис варений", aliases=["rice cooked"])

    result = tools.find_food(query="rice cooked")

    assert off_stub.requests == [] and usda_stub.requests == []
    assert [food["name"] for food in result["foods"]] == ["Рис варений"]
    assert "usda_results" not in result and "off_results" not in result


def test_library_miss_asks_both_sources(conn, monkeypatch):
    """OFF's branded hits don't hide USDA's generic food: both lists come back."""
    off_stub, usda_stub = OffStub("search_results.json"), UsdaStub("search_results.json")
    install_off(monkeypatch, off_stub)
    install_usda(monkeypatch, usda_stub)

    result = tools.find_food(query="granola")

    assert len(result["off_results"]) == 3
    assert len(result["usda_results"]) == 6
    assert len(off_stub.requests) == 1 and len(usda_stub.requests) == 1
    assert result["note"] == tools.FOUND


def test_without_a_key_usda_is_skipped_and_the_note_says_so(conn, monkeypatch):
    """conftest's client has no key: a request would fail the test."""
    install_off(monkeypatch, OffStub("search_results.json"))

    result = tools.find_food(query="granola")

    assert "usda_results" not in result
    assert len(result["off_results"]) == 3
    assert usda.NOT_CONFIGURED in result["note"]
    assert "USDA_FDC_API_KEY" in result["note"]


def test_barcode_only_does_not_ask_usda(conn, monkeypatch):
    """USDA has no barcodes: a barcode without a query is OFF's alone, and no USDA note."""
    install_off(monkeypatch, OffStub("product_found.json"))
    usda_stub = UsdaStub("search_results.json")
    install_usda(monkeypatch, usda_stub)

    result = tools.find_food(barcode="4820237692566")

    assert usda_stub.requests == []
    assert "usda_results" not in result
    assert result["note"] == tools.FOUND


def test_nothing_anywhere_asks_for_the_label(conn, monkeypatch):
    install_off(monkeypatch, off_without_results)
    install_usda(monkeypatch, UsdaStub("search_empty.json"))

    result = tools.find_food(query="nothing like this")

    assert result["off_results"] == [] and result["usda_results"] == []
    assert result["note"] == tools.NOT_FOUND


def test_usda_result_saves_through_save_food(conn, monkeypatch):
    install_off(monkeypatch, off_without_results)
    install_usda(monkeypatch, UsdaStub("search_results.json"))
    found = tools.find_food(query="rice cooked")["usda_results"][0]

    saved = tools.save_food(
        name=found["name"], source="usda", source_ref=found["source_ref"], **found["per_100g"]
    )

    assert saved["source"] == "usda" and saved["source_ref"] == "2710788"
    assert tools.find_food(query="rice white cooked")["foods"][0]["id"] == saved["id"]


# One source failing doesn't hide the other.


def test_off_failing_still_shows_usda(conn, monkeypatch):
    install_off(monkeypatch, OffStub("unavailable_503.html", status=503))
    install_usda(monkeypatch, UsdaStub("search_results.json"))

    result = tools.find_food(query="rice cooked")

    assert result["off_results"] == []
    assert result["usda_results"][0] == RICE
    assert "Open Food Facts is unavailable (HTTP 503)" in result["note"]
    assert "NOT saved" in result["note"]


def test_usda_failing_still_shows_off(conn, monkeypatch):
    install_off(monkeypatch, OffStub("search_results.json"))
    install_usda(monkeypatch, UsdaStub(status=503))

    result = tools.find_food(query="granola")

    assert len(result["off_results"]) == 3
    assert result["usda_results"] == []
    assert "USDA FoodData Central is unavailable (HTTP 503)" in result["note"]


def test_both_failing_is_an_error_naming_both(conn, monkeypatch):
    install_off(monkeypatch, OffStub(error=httpx2.ReadTimeout("t")))
    install_usda(monkeypatch, UsdaStub(status=502))

    with pytest.raises(CaloriesError) as error:
        tools.find_food(query="rice cooked")

    assert "Open Food Facts is unavailable (no answer in 10 s)" in str(error.value)
    assert "USDA FoodData Central is unavailable (HTTP 502)" in str(error.value)


def test_both_failing_reaches_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, OffStub(status=503))
    install_usda(monkeypatch, UsdaStub(status=503))

    result = call(server.build_server(), "find_food", {"query": "rice cooked"})

    assert result.is_error is True
    assert "USDA FoodData Central is unavailable (HTTP 503)" in result_text(result)
    assert KEY not in result_text(result)


def test_usda_results_reach_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, off_without_results)
    install_usda(monkeypatch, UsdaStub("search_results.json"))

    result = call(server.build_server(), "find_food", {"query": "rice cooked"})

    assert result.is_error is False
    assert result.structured_content["usda_results"][0] == RICE


# Mapping.


def test_search_maps_every_result():
    results = usda_client(UsdaStub("search_results.json")).search("rice cooked")

    assert [(food["source_ref"], food["per_100g"]) for food in results] == [
        ("2710788", {"kcal": 130, "protein": 2.5, "fat": 0.4, "carbs": 29.0}),
        # Foundation: no 1008, Atwater specific (2048) before general (2047).
        ("9000001", {"kcal": 58.2, "protein": 0.1, "fat": 0.2, "carbs": 15.7}),
        # Atwater general only; the kJ energy (1062) is not kcal.
        ("9000002", {"kcal": 382.1, "protein": 13.5, "fat": 5.9, "carbs": 68.7}),
        # Missing nutrient: null, not 0.
        ("9000003", {"kcal": 111, "protein": 2.6, "fat": None, "carbs": 23.0}),
        # Out of the input bounds (4240 kcal, 120 g, -1 g): null.
        ("9000004", {"kcal": None, "protein": None, "fat": None, "carbs": 28.0}),
        # 1008 in kJ isn't kcal: null.
        ("9000005", {"kcal": None, "protein": 2.6, "fat": 0.9, "carbs": 23.0}),
    ]
    assert all(food["source"] == "usda" and food["barcode"] is None for food in results)


@pytest.mark.parametrize(
    ("food", "expected"),
    [
        ({"fdcId": 1, "description": " Rice ", "foodNutrients": None}, ("Rice", "1")),
        ({"fdcId": "1", "description": None, "foodNutrients": ["x", {"value": 5}]}, (None, None)),
        ({"fdcId": True, "brandOwner": "Acme"}, (None, None)),
    ],
)
def test_food_out_tolerates_odd_shapes(food, expected):
    out = usda.food_out(food)

    assert (out["name"], out["source_ref"]) == expected
    assert out["per_100g"] == {"kcal": None, "protein": None, "fat": None, "carbs": None}


# The request and the key.


def test_request_sends_the_key_in_a_header_never_in_the_url():
    stub = UsdaStub("search_results.json")

    usda_client(stub, api_key=f" {KEY} ").search("rice cooked")

    (request,) = stub.requests
    assert request.url.host == "api.nal.usda.gov"
    assert request.url.path == "/fdc/v1/foods/search"
    assert request.url.params["query"] == "rice cooked"
    assert request.url.params["dataType"] == "Foundation,SR Legacy,Survey (FNDDS)"
    assert int(request.url.params["pageSize"]) == usda.SEARCH_LIMIT
    assert request.headers["X-Api-Key"] == KEY
    assert KEY not in str(request.url)
    assert request.headers["User-Agent"] == external.USER_AGENT
    assert re.fullmatch(r"calories-mcp/[\d.]+", external.USER_AGENT)


def test_request_log_lines_do_not_hold_the_key(caplog):
    """httpx2 logs each request's URL at INFO, and the server's log goes to stderr."""
    caplog.set_level(logging.DEBUG)

    usda_client(UsdaStub("search_results.json")).search("rice cooked")

    assert "/fdc/v1/foods/search" in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    ("value", "configured"), [(KEY, True), ("", False), ("   ", False), (None, False)]
)
def test_client_from_env(monkeypatch, value, configured):
    if value is None:
        monkeypatch.delenv(usda.KEY_ENV, raising=False)
    else:
        monkeypatch.setenv(usda.KEY_ENV, value)

    assert usda.client_from_env().configured is configured


def test_search_without_a_key_is_refused_without_a_request():
    stub = UsdaStub("search_results.json")

    with pytest.raises(CaloriesError, match="isn't configured"):
        usda_client(stub, api_key=None).search("rice")
    assert stub.requests == []


# Errors: never the key.


@pytest.mark.parametrize(
    ("stub", "message"),
    [
        *[
            (UsdaStub(status=status), f"unavailable \\(HTTP {status}\\); try later")
            for status in (500, 502, 503)
        ],
        (UsdaStub(error=httpx2.ReadTimeout(f"timeout ?api_key={KEY}")), r"no answer in 10 s"),
        (UsdaStub(error=httpx2.ConnectTimeout(KEY)), r"no answer in 10 s"),
        (UsdaStub(error=httpx2.ConnectError(f"refused {KEY}")), r"unavailable \(ConnectError\)"),
        (UsdaStub("not_json.html"), r"unreadable answer"),
        (UsdaStub(status=403), "refused the API key \\(HTTP 403\\): check USDA_FDC_API_KEY"),
        (UsdaStub(status=429), "rate limit reached \\(HTTP 429\\)"),
        (UsdaStub(status=400), "answered HTTP 400"),
    ],
    ids=["500", "502", "503", "read-timeout", "connect-timeout", "connect-error", "unreadable",
         "403", "429", "400"],
)  # fmt: skip
def test_errors_never_show_the_key(stub, message):
    """Exceptions that carry the key in their text (as a URL might) don't pass it on."""
    with pytest.raises(CaloriesError, match=message) as error:
        usda_client(stub).search("rice")

    assert KEY not in str(error.value)  # The SDK shows the model str(error) only.


# Rate limit.


def test_request_over_the_hourly_limit_is_refused_then_allowed_after_the_hour():
    clock = Clock()
    stub = UsdaStub("search_empty.json")
    client = usda_client(stub, clock=clock)

    for _ in range(usda.REQUESTS_PER_HOUR):
        client.search("rice")
    with pytest.raises(CaloriesError, match="limit of 1000 requests per hour.*try again in 3600 s"):
        client.search("rice")
    assert len(stub.requests) == usda.REQUESTS_PER_HOUR  # The refused call did not reach USDA.
    clock.now += 3600
    client.search("rice")
    assert len(stub.requests) == usda.REQUESTS_PER_HOUR + 1


def test_rate_limit_refusal_still_shows_off(conn, monkeypatch):
    install_off(monkeypatch, OffStub("search_results.json"))
    client = install_usda(monkeypatch, UsdaStub("search_empty.json"), clock=Clock())
    for _ in range(usda.REQUESTS_PER_HOUR):
        client.requests.acquire()

    result = tools.find_food(query="granola")

    assert len(result["off_results"]) == 3
    assert "USDA FoodData Central limit of 1000 requests per hour" in result["note"]


# The guard itself.


def test_a_real_usda_client_cannot_reach_the_network():
    with pytest.raises(RuntimeError, match="network access in a test"):
        usda.UsdaClient(KEY).search("rice")


def test_default_usda_client_is_not_configured_and_fails_on_any_request():
    """conftest's autouse client: no key, and a transport that fails the test."""
    assert usda.CLIENT.configured is False
    usda.CLIENT.api_key = KEY  # Reset by monkeypatch with the whole client after the test.
    with pytest.raises(AssertionError, match="unexpected USDA request"):
        usda.CLIENT.search("rice")
