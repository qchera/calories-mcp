"""Open Food Facts in `find_food`: the client, its mapping, rate limits and errors, all on
recorded-shape fixtures (`tests/fixtures/off/`) through `httpx2.MockTransport`; no network
(`conftest.no_network`)."""

import socket

import httpx2
import pytest
from helpers import OffStub, install_off
from test_server import call, result_text

from calories_mcp import library, off, server, tools
from calories_mcp.errors import CaloriesError

AXA = "4820237692566"


class Clock:
    """A manual clock for `RateLimiter`."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def save_granola(conn):
    return library.save_food(
        conn, name="Гранола", brand="Axa", barcode=AXA, kcal=424, protein=7.9, fat=11,
        carbs=71, source="label",
    )  # fmt: skip


# Library first.


def test_library_hit_does_not_call_off(conn, monkeypatch):
    stub = OffStub("product_found.json")
    install_off(monkeypatch, stub)
    save_granola(conn)

    by_name = tools.find_food(query="гранола")
    by_barcode = tools.find_food(barcode=AXA)

    assert stub.requests == []
    assert [food["name"] for food in by_name["foods"]] == ["Гранола"]
    assert by_barcode["foods"][0]["barcode"] == AXA
    assert "off_results" not in by_name and "off_results" not in by_barcode


def test_library_miss_by_barcode_returns_the_off_product_unsaved(conn, monkeypatch):
    stub = OffStub("product_found.json")
    install_off(monkeypatch, stub)

    result = tools.find_food(barcode=AXA)

    assert result["foods"] == []
    assert result["off_results"] == [
        {
            "name": "Granola лісові ягоди",
            "brand": "AXA",
            "barcode": AXA,
            "per_100g": {"kcal": 424, "protein": 7.9, "fat": 11, "carbs": 71},
            "serving_g": 100,
            "source": "off",
            "source_ref": AXA,
        }
    ]
    assert "NOT saved" in result["note"]
    (request,) = stub.requests
    assert request.url.path == f"/api/v2/product/{AXA}"
    assert request.url.host == "world.openfoodfacts.org"
    assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 0


def test_off_result_saves_through_save_food(conn, monkeypatch):
    """The model saves the chosen product itself: source off, source_ref = code."""
    install_off(monkeypatch, OffStub("product_found.json"))
    (found,) = tools.find_food(barcode=AXA)["off_results"]

    saved = tools.save_food(
        name=found["name"], brand=found["brand"], barcode=found["barcode"],
        serving_g=found["serving_g"], source="off", source_ref=found["source_ref"],
        **found["per_100g"],
    )  # fmt: skip

    assert saved["source"] == "off" and saved["source_ref"] == AXA
    assert tools.find_food(barcode=AXA)["foods"][0]["id"] == saved["id"]


def test_product_not_found_is_an_empty_list(conn, monkeypatch):
    install_off(monkeypatch, OffStub("product_not_found.json"))

    result = tools.find_food(barcode="4000000000001")

    assert result["off_results"] == []
    assert "label" in result["note"]


def test_product_http_404_is_an_empty_list(monkeypatch):
    client = install_off(monkeypatch, OffStub("product_not_found.json", status=404))

    assert client.product("4000000000001") == []


def test_non_digit_barcode_does_not_call_off(monkeypatch):
    stub = OffStub("product_found.json")
    client = install_off(monkeypatch, stub)

    assert client.product("../search") == []
    assert stub.requests == []


def test_library_miss_by_name_searches_off(conn, monkeypatch):
    stub = OffStub("search_results.json")
    install_off(monkeypatch, stub)

    result = tools.find_food(query="axa granola")

    (request,) = stub.requests
    assert request.url.path == "/cgi/search.pl"
    assert request.url.params["search_terms"] == "axa granola"
    assert request.url.params["json"] == "1"
    assert int(request.url.params["page_size"]) == off.SEARCH_LIMIT
    assert [food["barcode"] for food in result["off_results"]] == [
        "7310130013263",
        "4000000000002",
        "4000000000003",
    ]


def test_missing_nutrient_is_null_not_zero(conn, monkeypatch):
    install_off(monkeypatch, OffStub("search_results.json"))

    missing_fat = tools.find_food(query="granola")["off_results"][1]

    assert missing_fat["per_100g"] == {"kcal": 410, "protein": 9.0, "fat": None, "carbs": 64}
    assert missing_fat["serving_g"] == 40  # "40" with unit g.


def test_out_of_range_values_are_null(conn, monkeypatch):
    """Bad crowd data (4240 kcal, 120 g fat per 100 g) would fail save_food: null instead.
    A serving in ml is not grams: null."""
    install_off(monkeypatch, OffStub("search_results.json"))

    bogus = tools.find_food(query="granola")["off_results"][2]

    assert bogus["per_100g"] == {"kcal": None, "protein": 8, "fat": None, "carbs": 70}
    assert bogus["serving_g"] is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("abc", None),
        (True, None),
        (float("inf"), None),
        (float("nan"), None),
        (-1, None),
        (1000.1, None),
        (1000, 1000),
        (0, 0),
        ("12.5", 12.5),
    ],
)
def test_kcal_mapping(value, expected):
    product = {"code": "1", "nutriments": {"energy-kcal_100g": value}}

    assert off.product_out(product)["per_100g"]["kcal"] == expected


def test_product_without_nutriments_maps_to_nulls():
    assert off.product_out({"code": "1", "product_name": " "}) == {
        "name": None,
        "brand": None,
        "barcode": "1",
        "per_100g": dict.fromkeys(library.MACROS),
        "serving_g": None,
        "source": "off",
        "source_ref": "1",
    }


def test_user_agent_is_generic(monkeypatch):
    stub = OffStub("product_found.json")
    client = install_off(monkeypatch, stub)

    client.product(AXA)

    assert off.USER_AGENT == "calories-mcp/0.1.0"
    assert stub.requests[0].headers["User-Agent"] == "calories-mcp/0.1.0"


# Errors.


@pytest.mark.parametrize("status", [500, 502, 503])
def test_server_error_is_unavailable(monkeypatch, status):
    client = install_off(monkeypatch, OffStub("unavailable_503.html", status=status))

    with pytest.raises(CaloriesError, match=f"Open Food Facts is unavailable \\(HTTP {status}\\)"):
        client.search("granola")


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (httpx2.ReadTimeout("timed out"), "no answer in 10 s"),
        (httpx2.ConnectTimeout("timed out"), "no answer in 10 s"),
        (httpx2.ConnectError("refused"), "ConnectError"),
    ],
)
def test_network_errors_are_unavailable(monkeypatch, error, reason):
    client = install_off(monkeypatch, OffStub(error=error))

    with pytest.raises(CaloriesError, match=f"unavailable \\({reason}\\).*from the label"):
        client.product(AXA)


def test_unreadable_answer_is_unavailable(monkeypatch):
    client = install_off(monkeypatch, OffStub("unavailable_503.html"))

    with pytest.raises(CaloriesError, match="unreadable answer"):
        client.search("granola")


def test_client_error_status_is_reported(monkeypatch):
    client = install_off(monkeypatch, OffStub("product_not_found.json", status=429))

    with pytest.raises(CaloriesError, match="HTTP 429"):
        client.search("granola")


def test_timeout_is_10_seconds():
    assert off.client()._http.timeout == httpx2.Timeout(10.0)


def test_503_reaches_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, OffStub("unavailable_503.html", status=503))

    result = call(server.build_server(), "find_food", {"barcode": AXA})

    assert result.is_error is True
    assert result_text(result).endswith(
        "Open Food Facts is unavailable (HTTP 503); try later or enter values from the label"
    )


def test_timeout_reaches_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, OffStub(error=httpx2.ReadTimeout("timed out")))

    result = call(server.build_server(), "find_food", {"query": "granola"})

    assert result.is_error is True
    assert "no answer in 10 s" in result_text(result)


def test_off_results_reach_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, OffStub("product_found.json"))

    result = call(server.build_server(), "find_food", {"barcode": AXA})

    assert result.is_error is False
    assert result.structured_content["foods"] == []
    assert result.structured_content["off_results"][0]["per_100g"]["kcal"] == 424


# Rate limits.


def test_11th_search_in_a_minute_is_refused_then_allowed_after_the_window(monkeypatch):
    clock = Clock()
    stub = OffStub("search_results.json")
    client = install_off(monkeypatch, stub, clock=clock)

    for _ in range(10):
        client.search("granola")
        clock.now += 1
    with pytest.raises(CaloriesError, match="limit of 10 searches per minute.*try again in 50 s"):
        client.search("granola")
    assert len(stub.requests) == 10  # The refused search did not reach OFF.

    clock.now += 50  # 60 s after the first search.
    client.search("granola")
    assert len(stub.requests) == 11


def test_16th_product_read_in_a_minute_is_refused(monkeypatch):
    clock = Clock()
    client = install_off(monkeypatch, OffStub("product_found.json"), clock=clock)

    for _ in range(15):
        client.product(AXA)
    with pytest.raises(CaloriesError, match="limit of 15 product reads per minute"):
        client.product(AXA)
    client.search("granola")  # Searches have their own limit.

    clock.now += 60
    client.product(AXA)


def test_rate_limit_reaches_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, OffStub("search_results.json"), clock=Clock())
    mcp = server.build_server()

    for _ in range(10):
        assert call(mcp, "find_food", {"query": "granola"}).is_error is False
    result = call(mcp, "find_food", {"query": "granola"})

    assert result.is_error is True
    assert "limit of 10 searches per minute" in result_text(result)


def test_rate_limiter_window_slides():
    clock = Clock()
    limiter = off.RateLimiter(2, "calls", clock=clock)

    limiter.acquire()
    clock.now += 30
    limiter.acquire()
    clock.now += 29.9
    with pytest.raises(CaloriesError, match="try again in 1 s"):
        limiter.acquire()
    clock.now += 0.1  # The first call is now 60 s old.
    limiter.acquire()


# The no-network guard itself.


def test_tests_cannot_reach_the_network():
    with pytest.raises(RuntimeError, match="network access in a test"):
        socket.create_connection(("world.openfoodfacts.org", 443))
    with pytest.raises(RuntimeError, match="network access in a test"):
        socket.getaddrinfo("world.openfoodfacts.org", 443)


def test_a_real_off_client_cannot_reach_the_network():
    """A client with the default transport fails instead of going out."""
    with pytest.raises(RuntimeError, match="network access in a test"):
        off.OffClient().product(AXA)


def test_default_off_client_fails_on_any_request(conn):
    """conftest's autouse client: a test that forgets to install a stub fails loudly."""
    with pytest.raises(AssertionError, match="unexpected Open Food Facts request"):
        tools.find_food(query="nothing saved")
