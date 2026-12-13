"""Open Food Facts in `find_food`: the client, its mapping, rate limits and errors, all on
recorded-shape fixtures (`tests/fixtures/off/`) through `httpx2.MockTransport`; no network
(`conftest.no_network`)."""

import re
import socket

import httpx2
import pytest
from helpers import OffStub, call, install_off, off_client, off_fixture, result_text, save_food

from calories_mcp import library, off, server, tools
from calories_mcp.errors import CaloriesError
from calories_mcp.external import RateLimiter

AXA = "4820237692566"


class Clock:
    """A manual clock for `RateLimiter`."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# Library first.


def test_library_hit_does_not_call_off(conn, monkeypatch):
    stub = OffStub("product_found.json")
    install_off(monkeypatch, stub)
    save_food(conn, name="Гранола", brand="Axa", barcode=AXA)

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


@pytest.mark.parametrize("typed", ["4 820237 692566", "4820237-692566", " 4820237 - 692566 "])
def test_barcode_typed_in_groups_reaches_off_as_digits(conn, monkeypatch, typed):
    """A barcode as printed on the pack (digit groups, hyphens) is sent as plain digits."""
    stub = OffStub("product_found.json")
    install_off(monkeypatch, stub)

    result = tools.find_food(barcode=typed)

    assert [found["barcode"] for found in result["off_results"]] == [AXA]
    (request,) = stub.requests
    assert request.url.path == f"/api/v2/product/{AXA}"


UPC_A = "012345678905"  # As printed on a US pack: 12 digits.
UPC_AS_EAN = "0012345678905"  # What OFF returns as `code` for it (checked live 13.12.2026).


def test_off_product_saved_from_its_code_is_found_by_the_typed_upc_a(conn, monkeypatch):
    """The owner types the 12-digit UPC-A; OFF answers code "0012345678905". After saving that
    product, the typed UPC-A finds it in the library without asking OFF again."""
    product = off_fixture("product_found.json").replace(AXA, UPC_AS_EAN)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(200, text=product)

    install_off(monkeypatch, handler)
    (found,) = tools.find_food(barcode=UPC_A)["off_results"]
    tools.save_food(
        name=found["name"], barcode=found["barcode"], source="off",
        source_ref=found["source_ref"], **found["per_100g"],
    )  # fmt: skip

    result = tools.find_food(barcode=UPC_A)

    assert [food["barcode"] for food in result["foods"]] == [UPC_AS_EAN]
    assert "off_results" not in result
    (request,) = requests  # Only the first lookup reached OFF.
    assert request.url.path == f"/api/v2/product/{UPC_AS_EAN}"


AXA_14 = "0" + AXA  # A 14-digit spelling OFF answers with its 13-digit `code`.


def test_off_result_keeps_the_requested_barcode_so_the_same_typing_hits_the_library(
    conn, monkeypatch
):
    """OFF rewrites some codes (a 14-digit code with a leading 0 comes back as 13 digits).
    The result's `barcode` is the code the owner asked for and `source_ref` is OFF's code, so
    after saving it the same typing finds it in the library without asking OFF again."""
    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(200, text=off_fixture("product_found.json"))

    install_off(monkeypatch, handler)
    (found,) = tools.find_food(barcode=AXA_14)["off_results"]

    assert found["barcode"] == AXA_14
    assert found["source_ref"] == AXA
    tools.save_food(
        name=found["name"], barcode=found["barcode"], source="off",
        source_ref=found["source_ref"], **found["per_100g"],
    )  # fmt: skip

    result = tools.find_food(barcode=AXA_14)

    assert [food["barcode"] for food in result["foods"]] == [AXA_14]
    assert "off_results" not in result
    assert len(requests) == 1  # Only the first lookup reached OFF.


@pytest.mark.parametrize("code", [UPC_A, "0 12345 67890 5", UPC_AS_EAN])
def test_product_out_gives_the_canonical_barcode(code):
    """Whatever spelling OFF sends, `barcode` and `source_ref` are `normalize_barcode()`'s
    form: what a saved row holds and the owner's typed code normalizes to."""
    found = off.product_out({"code": code})

    assert found["barcode"] == found["source_ref"] == UPC_AS_EAN


def test_barcode_not_all_digits_after_normalization_does_not_call_off():
    stub = OffStub("product_found.json")
    client = off_client(stub)

    assert client.find(None, "48-20 abc") == []
    assert client.product("4820 x") is None
    assert stub.requests == []


def test_product_not_found_is_an_empty_list(conn, monkeypatch):
    install_off(monkeypatch, OffStub("product_not_found.json"))

    result = tools.find_food(barcode="4000000000001")

    assert result["off_results"] == []
    assert "label" in result["note"]


def test_product_http_404_is_none():
    client = off_client(OffStub("product_not_found.json", status=404))

    assert client.product("4000000000001") is None


def test_non_digit_barcode_does_not_call_off():
    stub = OffStub("product_found.json")
    client = off_client(stub)

    assert client.product("../search") is None
    assert stub.requests == []


def off_routes(request: httpx2.Request) -> httpx2.Response:
    """OFF without this product, with search results."""
    if request.url.path.startswith("/api/v2/product/"):
        return httpx2.Response(200, text=off_fixture("product_not_found.json"))
    return httpx2.Response(200, text=off_fixture("search_results.json"))


@pytest.mark.parametrize(
    ("barcode", "paths"),
    [
        ("4000000000999", ["/api/v2/product/4000000000999", "/cgi/search.pl"]),
        ("not a code", ["/cgi/search.pl"]),
    ],
)
def test_barcode_that_finds_nothing_falls_through_to_a_name_search(
    conn, monkeypatch, barcode, paths
):
    """As in the library: barcode first, then the query when the barcode finds nothing."""
    requests = []

    def handler(request):
        requests.append(request)
        return off_routes(request)

    install_off(monkeypatch, handler)

    result = tools.find_food(query="granola", barcode=f" {barcode} ")

    assert [request.url.path for request in requests] == paths
    assert requests[-1].url.params["search_terms"] == "granola"
    assert len(result["off_results"]) == 3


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


def test_user_agent_is_generic():
    stub = OffStub("product_found.json")

    off_client(stub).product(AXA)

    assert re.fullmatch(r"calories-mcp/[\d.]+", off.USER_AGENT)
    assert stub.requests[0].headers["User-Agent"] == off.USER_AGENT


# Errors.


@pytest.mark.parametrize(
    ("stub", "lookup", "message"),
    [
        *[
            (
                OffStub("unavailable_503.html", status=status),
                "search",
                f"Open Food Facts is unavailable \\(HTTP {status}\\)",
            )
            for status in (500, 502, 503)
        ],
        (OffStub(error=httpx2.ReadTimeout("t")), "product", r"unavailable \(no answer in 10 s\)"),
        (OffStub(error=httpx2.ConnectTimeout("t")), "product", r"unavailable \(no answer in 10 s\)"),
        (OffStub(error=httpx2.ConnectError("refused")), "product", r"unavailable \(ConnectError\)"),
        (OffStub("unavailable_503.html"), "search", r"unavailable \(unreadable answer\)"),
        (OffStub("product_not_found.json", status=429), "search", "answered HTTP 429"),
    ],
    ids=["500", "502", "503", "read-timeout", "connect-timeout", "connect-error", "unreadable",
         "429"],
)  # fmt: skip
def test_client_errors(stub, lookup, message):
    """Every failure is a CaloriesError; "unavailable" ones also point to the label."""
    client = off_client(stub)

    with pytest.raises(CaloriesError, match=message) as error:
        client.search("granola") if lookup == "search" else client.product(AXA)
    if "unavailable" in message:
        assert str(error.value).endswith("try later or enter values from the label")


def test_timeout_is_10_seconds():
    assert off.TIMEOUT_S == 10


@pytest.mark.parametrize(
    ("stub", "arguments", "message"),
    [
        (
            OffStub("unavailable_503.html", status=503),
            {"barcode": AXA},
            "Open Food Facts is unavailable (HTTP 503); try later or enter values from the label",
        ),
        (
            OffStub(error=httpx2.ReadTimeout("timed out")),
            {"query": "granola"},
            off.UNAVAILABLE.format(reason="no answer in 10 s"),
        ),
    ],
    ids=["503", "timeout"],
)
def test_off_errors_reach_the_model_through_the_server(monkeypatch, stub, arguments, message):
    install_off(monkeypatch, stub)

    result = call(server.build_server(), "find_food", arguments)

    assert result.is_error is True
    assert result_text(result).endswith(message)


def test_off_results_reach_the_model_through_the_server(monkeypatch):
    install_off(monkeypatch, OffStub("product_found.json"))

    result = call(server.build_server(), "find_food", {"barcode": AXA})

    assert result.is_error is False
    assert result.structured_content["foods"] == []
    assert result.structured_content["off_results"][0]["per_100g"]["kcal"] == 424


# Rate limits.


@pytest.mark.parametrize(
    ("lookup", "limit", "what", "fixture"),
    [
        ("search", off.SEARCHES_PER_MINUTE, "searches", "search_results.json"),
        ("product", off.PRODUCT_READS_PER_MINUTE, "product reads", "product_found.json"),
    ],
)
def test_call_over_the_limit_is_refused_without_reaching_off(lookup, limit, what, fixture):
    """10 searches / 15 product reads a minute, each with its own limiter."""
    stub = OffStub(fixture)
    client = off_client(stub, clock=Clock())
    look_up = {"search": lambda: client.search("granola"), "product": lambda: client.product(AXA)}
    other = "product" if lookup == "search" else "search"

    for _ in range(limit):
        look_up[lookup]()
    with pytest.raises(CaloriesError, match=f"limit of {limit} {what} per minute"):
        look_up[lookup]()
    assert len(stub.requests) == limit  # The refused call did not reach OFF.
    look_up[other]()  # The other kind has its own limit.
    assert len(stub.requests) == limit + 1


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
    limiter = RateLimiter(2, "calls", service="Open Food Facts", clock=clock)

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
