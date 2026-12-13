"""The food library: save, update and find (temporary database, synthetic foods)."""

import math

import pytest
from helpers import save_food

from calories_mcp import library
from calories_mcp.errors import CaloriesError


def test_save_food_returns_per_100g_values_and_alias_keys(conn):
    food = save_food(conn, brand=" Axa ", serving_g=40, aliases=["  Гранола ", "гранола", "Мюслі"])

    assert food["name"] == "гранола axa"
    assert food["brand"] == "Axa"
    assert food["per_100g"] == {"kcal": 437.0, "protein": 9.5, "fat": 18.0, "carbs": 58.0}
    assert food["serving_g"] == 40
    assert food["verified"] is False
    assert food["aliases"] == ["гранола", "мюслі"]


def test_unknown_macro_is_stored_as_null_not_zero(conn):
    food = save_food(conn, fat=None)

    assert food["per_100g"]["fat"] is None
    assert conn.execute("SELECT fat FROM foods").fetchone()[0] is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name": "  "}, "can't be empty"),
        ({"kcal": -1}, "kcal must be between 0 and 1000"),
        ({"serving_g": 0}, "serving_g must be greater than 0 and at most 5000"),
        ({"source": "guess"}, "source must be one of"),
    ],
)
def test_save_food_rejects_bad_values(conn, fields, message):
    with pytest.raises(CaloriesError, match=message):
        save_food(conn, **fields)


@pytest.mark.parametrize(
    "fields",
    [{"kcal": math.inf}, {"protein": math.nan}, {"serving_g": math.inf}, {"serving_g": math.nan}],
)
def test_non_finite_values_are_rejected_and_write_nothing(conn, fields):
    """For direct callers: the tools' `allow_inf_nan=False` does not protect them."""
    food = save_food(conn)
    field = next(iter(fields))

    with pytest.raises(CaloriesError, match=f"{field} must be (between|greater than)"):
        save_food(conn, name="Сіль", **fields)
    with pytest.raises(CaloriesError, match=f"{field} must be (between|greater than)"):
        library.update_food(conn, food["id"], fields)

    assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 1
    assert library.find_food(conn, query="гранола")[0] == food


def test_duplicate_barcode_names_the_existing_food(conn):
    first = save_food(conn, barcode="4820000000001")

    with pytest.raises(CaloriesError, match=f'food {first["id"]} "гранола axa"'):
        save_food(conn, name="інша гранола", barcode=" 4820000000001 ")
    assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 1


@pytest.mark.parametrize("query", ["Гранола", "ГРАНОЛА AXA", "axa", "  гран  ", "мюслі"])
def test_find_food_is_case_insensitive_for_cyrillic(conn, query):
    """SQLite's lower() folds ASCII only; the search must still find "гранола axa"."""
    food = save_food(conn, aliases=["Мюслі"])
    save_food(conn, name="Йогурт грецький")

    assert [found["id"] for found in library.find_food(conn, query=query)] == [food["id"]]


def test_find_food_matches_every_word_across_name_brand_and_alias(conn):
    food = save_food(conn, name="Гранола", brand="Axa", aliases=["сніданок"])
    save_food(conn, name="Гранола", brand="Інша")

    assert [f["id"] for f in library.find_food(conn, query="axa гранола")] == [food["id"]]
    assert [f["id"] for f in library.find_food(conn, query="сніданок axa")] == [food["id"]]


def test_find_food_puts_exact_matches_first(conn):
    longer = save_food(conn, name="йогурт з ягодами")
    exact = save_food(conn, name="Йогурт")
    by_alias = save_food(conn, name="Греко", aliases=["йогурт"])

    ids = [f["id"] for f in library.find_food(conn, query="йогурт")]

    assert ids[2] == longer["id"]
    assert set(ids[:2]) == {exact["id"], by_alias["id"]}


def test_find_food_by_barcode(conn):
    food = save_food(conn, barcode="4820000000001")
    save_food(conn, name="інша", barcode="4820000000002")

    assert [f["id"] for f in library.find_food(conn, barcode="4820000000001")] == [food["id"]]
    assert library.find_food(conn, barcode="0000") == []


GROUPED = "4 820237 692566"  # As printed on the pack, in digit groups.


def test_save_food_stores_the_barcode_as_digits_only(conn):
    """A barcode typed in digit groups or with hyphens is stored canonical, so an exact
    lookup by the plain code finds it."""
    food = save_food(conn, barcode=GROUPED)

    assert food["barcode"] == "4820237692566"
    assert [f["id"] for f in library.find_food(conn, barcode="4820237692566")] == [food["id"]]
    assert [f["id"] for f in library.find_food(conn, barcode="4820237-692566")] == [food["id"]]


def test_update_food_stores_the_barcode_as_digits_only(conn):
    food = save_food(conn)

    assert library.update_food(conn, food["id"], {"barcode": "4820237-692566"})["barcode"] == (
        "4820237692566"
    )


def test_duplicate_barcode_in_another_spelling_is_taken(conn):
    first = save_food(conn, barcode=GROUPED)

    with pytest.raises(CaloriesError, match=f'food {first["id"]} "гранола axa"'):
        save_food(conn, name="інша гранола", barcode="4820237 692566")
    other = save_food(conn, name="інша гранола")
    with pytest.raises(CaloriesError, match=f'food {first["id"]} "гранола axa"'):
        library.update_food(conn, other["id"], {"barcode": "4820237-692566"})
    assert conn.execute("SELECT count(*) FROM foods WHERE barcode IS NOT NULL").fetchone()[0] == 1


def test_save_food_stores_a_upc_a_as_the_13_digit_ean(conn):
    """A 12-digit UPC-A is stored with a leading 0, the form Open Food Facts returns, so the
    owner's typed UPC and an OFF product's code meet in one row."""
    food = save_food(conn, barcode="012345678905")

    assert food["barcode"] == "0012345678905"
    assert [f["id"] for f in library.find_food(conn, barcode="012345678905")] == [food["id"]]
    assert [f["id"] for f in library.find_food(conn, barcode="0012345678905")] == [food["id"]]


@pytest.mark.parametrize(
    ("first", "second"), [("012345678905", "0012345678905"), ("0012345678905", "0 12345 67890 5")]
)
def test_duplicate_upc_a_and_ean_13_spelling_is_taken(conn, first, second):
    saved = save_food(conn, barcode=first)

    with pytest.raises(CaloriesError, match=f'food {saved["id"]} "гранола axa"'):
        save_food(conn, name="інша гранола", barcode=second)
    other = save_food(conn, name="інша гранола")
    with pytest.raises(CaloriesError, match=f'food {saved["id"]} "гранола axa"'):
        library.update_food(conn, other["id"], {"barcode": second})


def test_find_food_without_match_is_empty(conn):
    save_food(conn)

    assert library.find_food(conn, query="борщ") == []


def test_find_food_needs_a_query_or_barcode(conn):
    with pytest.raises(CaloriesError, match="query"):
        library.find_food(conn)


def test_find_food_returns_at_most_ten(conn):
    for number in range(12):
        save_food(conn, name=f"гранола {number}")

    assert len(library.find_food(conn, query="гранола")) == library.FIND_LIMIT


def test_update_food_changes_only_given_fields_and_aliases(conn):
    food = save_food(conn, aliases=["гранола", "мюслі"])

    updated = library.update_food(
        conn,
        food["id"],
        {"kcal": 424.0, "fat": None, "verified": True},
        add_aliases=["Axa"],
        remove_aliases=["МЮСЛІ", "немає такого"],
    )

    assert updated["per_100g"] == {"kcal": 424.0, "protein": 9.5, "fat": 18.0, "carbs": 58.0}
    assert updated["verified"] is True
    assert updated["aliases"] == ["axa", "гранола"]


def test_update_food_rename_is_found_by_new_name_only(conn):
    food = save_food(conn)

    library.update_food(conn, food["id"], {"name": "Гранола медова"})

    assert [f["id"] for f in library.find_food(conn, query="медова")] == [food["id"]]
    assert library.find_food(conn, query="axa") == []


def test_update_food_rejects_a_barcode_of_another_food(conn):
    save_food(conn, barcode="111")
    other = save_food(conn, name="інша")

    with pytest.raises(CaloriesError, match="already saved"):
        library.update_food(conn, other["id"], {"barcode": "111"})
    # Its own barcode again is fine.
    library.update_food(conn, other["id"], {"barcode": "222"})
    library.update_food(conn, other["id"], {"barcode": "222"})


def test_update_food_unknown_id_and_nothing_to_change(conn):
    with pytest.raises(CaloriesError, match="No food with id 99"):
        library.update_food(conn, 99, {"kcal": 1.0})
    food = save_food(conn)
    with pytest.raises(CaloriesError, match="Nothing to change"):
        library.update_food(conn, food["id"], {"kcal": None})


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"kcal": 1e308}, "kcal must be between 0 and 1000"),
        ({"kcal": 1000.1}, "kcal must be between 0 and 1000"),
        ({"protein": 100.1}, "protein must be between 0 and 100"),
        ({"fat": -0.1}, "fat must be between 0 and 100"),
        ({"carbs": 1e308}, "carbs must be between 0 and 100"),
        ({"serving_g": 5000.1}, "serving_g must be greater than 0 and at most 5000"),
    ],
)
def test_out_of_range_values_are_rejected_and_write_nothing(conn, fields, message):
    """Code review (medium): kcal=1e308 was saved and made logged entries overflow to inf."""
    food = save_food(conn)

    with pytest.raises(CaloriesError, match=message):
        save_food(conn, name="Сіль", **fields)
    with pytest.raises(CaloriesError, match=message):
        library.update_food(conn, food["id"], fields)

    assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 1
    assert library.find_food(conn, query="гранола")[0] == food


def test_boundary_values_are_accepted(conn):
    food = save_food(conn, kcal=1000, protein=100, fat=0, carbs=100, serving_g=5000)

    assert food["per_100g"] == {"kcal": 1000, "protein": 100, "fat": 0, "carbs": 100}
    assert food["serving_g"] == 5000


def test_pure_fat_at_902_kcal_is_accepted(conn):
    """Code review (medium, round 3): USDA lists lard, beef tallow and cod liver oil at
    902 kcal per 100 g, so a 900 kcal cap rejected real foods."""
    food = save_food(conn, name="Смалець", kcal=902, protein=0, fat=100, carbs=0)

    assert food["per_100g"] == {"kcal": 902, "protein": 0, "fat": 100, "carbs": 0}


def test_bounds_are_input_only_an_older_row_stays_usable(conn):
    """A food saved before the bounds (here 1500 kcal, written directly) is still read and
    can have other fields corrected: only the values given are checked."""
    food = save_food(conn)
    conn.execute("UPDATE foods SET kcal = 1500 WHERE id = ?", (food["id"],))

    updated = library.update_food(conn, food["id"], {"name": "гранола стара"})

    assert updated["per_100g"]["kcal"] == 1500
    assert updated["name"] == "гранола стара"
