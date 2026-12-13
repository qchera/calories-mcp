"""Recipes: save, update, find, and logging a recipe by portion or by grams of the cooked
dish (temporary database, synthetic foods)."""

import math
import socket

import pytest
from helpers import NOW, TODAY, log
from pydantic import ValidationError

from calories_mcp import diary, library, recipes
from calories_mcp.diary import LogItem
from calories_mcp.errors import CaloriesError
from calories_mcp.recipes import RecipeItem


@pytest.fixture
def capellini(conn):
    return library.save_food(
        conn, name="Капеліні Barilla", kcal=359.0, protein=12.5, fat=2.0, carbs=71.0, source="label"
    )["id"]


@pytest.fixture
def mince(conn):
    return library.save_food(
        conn, name="Курячий фарш", kcal=143.0, protein=17.4, fat=8.1, carbs=0.0, source="label"
    )["id"]


@pytest.fixture
def paste(conn):
    """A food with an unknown fat value."""
    return library.save_food(
        conn, name="Томатна паста", kcal=82.0, protein=4.3, fat=None, carbs=16.0, source="label"
    )["id"]


def items(*pairs):
    return [RecipeItem(food_id=food_id, grams=grams) for food_id, grams in pairs]


@pytest.fixture
def pasta(conn, capellini, mince):
    """«Капеліні з фаршем»: 500 g capellini + 400 g mince, 2 portions, 1350 g cooked."""
    return recipes.save_recipe(
        conn,
        name="Капеліні з фаршем",
        items=items((capellini, 500), (mince, 400)),
        portions=2,
        cooked_weight_g=1350,
    )


# The whole pot: 500 g × per-100 g of capellini + 400 g × per-100 g of mince.
POT = {
    "kcal": 359 * 5 + 143 * 4,  # 2367
    "protein": 12.5 * 5 + 17.4 * 4,  # 132.1
    "fat": 2.0 * 5 + 8.1 * 4,  # 42.4
    "carbs": 71.0 * 5,  # 355
}


def db_entry(conn, entry_id):
    return conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_half_capellini_with_mince_is_computed_from_the_recipe(conn, pasta, no_network):
    """BACKLOG A4: ½ portion of «Капеліні з фаршем» from the recipe, no network: totals / 4."""
    entry = log(conn, {"recipe_id": pasta["id"], "portions": 0.5})["logged"][0]

    row = db_entry(conn, entry["id"])
    for field, value in POT.items():
        assert row[field] == pytest.approx(value / 4)
    assert (row["recipe_id"], row["food_id"]) == (pasta["id"], None)
    assert (row["portions"], row["grams"]) == (0.5, None)
    assert row["name_snapshot"] == "Капеліні з фаршем"
    assert entry["name"] == "Капеліні з фаршем"
    assert entry["portions"] == 0.5
    assert entry["grams"] is None
    assert (entry["kcal"], entry["protein"], entry["fat"], entry["carbs"]) == (
        591.8,
        33.0,
        10.6,
        88.8,
    )


def test_grams_of_the_cooked_dish_scale_by_cooked_weight(conn, pasta, no_network):
    entry = log(conn, {"recipe_id": pasta["id"], "grams": 300})["logged"][0]

    row = db_entry(conn, entry["id"])
    for field, value in POT.items():
        assert row[field] == pytest.approx(value * 300 / 1350)
    assert (row["grams"], row["portions"]) == (300, None)
    assert entry["kcal"] == 526.0
    day = diary.get_day(conn, TODAY)
    assert day["totals"]["kcal"] == 526.0
    assert day["totals"]["incomplete"] == 0


def test_saved_recipe_shows_items_totals_per_portion_and_per_100g(pasta, capellini, mince):
    assert pasta["name"] == "Капеліні з фаршем"
    assert (pasta["portions"], pasta["cooked_weight_g"]) == (2, 1350)
    assert pasta["items"] == [
        {
            "food_id": capellini,
            "name": "Капеліні Barilla",
            "grams": 500,
            "kcal": 1795.0,
            "protein": 62.5,
            "fat": 10.0,
            "carbs": 355.0,
        },
        {
            "food_id": mince,
            "name": "Курячий фарш",
            "grams": 400,
            "kcal": 572.0,
            "protein": 69.6,
            "fat": 32.4,
            "carbs": 0.0,
        },
    ]
    assert pasta["totals"] == {"kcal": 2367.0, "protein": 132.1, "fat": 42.4, "carbs": 355.0}
    assert pasta["per_portion"] == {"kcal": 1183.5, "protein": 66.0, "fat": 21.2, "carbs": 177.5}
    assert pasta["per_100g"] == {"kcal": 175.3, "protein": 9.8, "fat": 3.1, "carbs": 26.3}


def test_weight_only_recipe_has_no_per_portion(conn, capellini):
    recipe = recipes.save_recipe(
        conn, name="Капеліні", items=items((capellini, 100)), cooked_weight_g=250
    )

    assert recipe["portions"] is None
    assert recipe["per_portion"] is None
    assert recipe["per_100g"]["kcal"] == pytest.approx(143.6)


def test_unknown_nutrient_in_an_ingredient_is_unknown_for_the_dish(conn, capellini, paste):
    recipe = recipes.save_recipe(
        conn, name="Паста з томатом", items=items((capellini, 200), (paste, 50)), portions=2
    )

    assert recipe["items"][1]["fat"] is None
    assert recipe["totals"]["fat"] is None  # Unknown, not 4 g from capellini alone.
    assert recipe["per_portion"]["fat"] is None
    assert recipe["totals"]["kcal"] == 759.0
    entry = log(conn, {"recipe_id": recipe["id"], "portions": 1})["logged"][0]
    assert entry["fat"] is None
    assert db_entry(conn, entry["id"])["fat"] is None
    assert entry["kcal"] == 379.5
    assert diary.get_day(conn, TODAY)["totals"]["incomplete"] == 1


def test_recipe_needs_portions_or_cooked_weight(conn, capellini):
    with pytest.raises(CaloriesError, match="portions .*cooked_weight_g"):
        recipes.save_recipe(conn, name="Капеліні", items=items((capellini, 100)))
    assert conn.execute("SELECT count(*) FROM recipes").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("pairs", "fields", "message"),
    [
        ([("capellini", 100)], {"portions": 0}, "portions must be between 0.1 and 100"),
        (
            [("capellini", 100)],
            {"cooked_weight_g": -5},
            "cooked_weight_g must be between 1 and 100000",
        ),
        ([("capellini", 100)], {"name": "  ", "portions": 1}, "can't be empty"),
        ([("capellini", 100), (99, 50)], {"portions": 1}, "No food with id 99"),
        ([("capellini", 100), ("capellini", 50)], {"portions": 1}, "listed twice"),
        ([], {"portions": 1}, "at least one ingredient"),
    ],
)
def test_save_recipe_errors_write_nothing(conn, capellini, pairs, fields, message):
    """`pairs` are (food, grams); the food "capellini" stands for the fixture's id."""
    resolved = [(capellini if food == "capellini" else food, grams) for food, grams in pairs]

    with pytest.raises(CaloriesError, match=message):
        recipes.save_recipe(conn, **{"name": "Капеліні", "items": items(*resolved), **fields})

    assert conn.execute("SELECT count(*) FROM recipes").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recipe_items").fetchone()[0] == 0


def test_ingredient_grams_must_be_positive():
    with pytest.raises(ValidationError):
        RecipeItem(food_id=1, grams=0)


def test_taken_name_folds_case_and_cyrillic(conn, capellini):
    borshch = recipes.save_recipe(conn, name="Борщ", items=items((capellini, 100)), portions=4)

    with pytest.raises(CaloriesError, match=f'Recipe {borshch["id"]} "Борщ" already has'):
        recipes.save_recipe(conn, name="  борщ ", items=items((capellini, 100)), portions=4)


@pytest.mark.parametrize(
    ("amount", "logged", "message"),
    [
        ({"cooked_weight_g": 250}, {"portions": 1}, "has no portions"),
        ({"portions": 2}, {"grams": 100}, "has no cooked_weight_g"),
    ],
    ids=["portions-on-weight-only", "grams-on-portions-only"],
)
def test_logging_in_an_amount_the_recipe_lacks_is_an_error(
    conn, capellini, amount, logged, message
):
    recipe = recipes.save_recipe(conn, name="Капеліні", items=items((capellini, 100)), **amount)

    with pytest.raises(CaloriesError, match=message):
        log(conn, {"recipe_id": recipe["id"], **logged})


def test_unknown_recipe_is_an_error(conn):
    with pytest.raises(CaloriesError, match="No recipe with id 7"):
        log(conn, {"recipe_id": 7, "portions": 1})


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ({"recipe_id": 1, "servings": 1}, "servings are for a food"),
        ({"food_id": 1, "recipe_id": 1, "grams": 10}, "exactly one of food_id or recipe_id"),
        ({"grams": 10}, "exactly one of food_id or recipe_id"),
        ({"food_id": 1, "portions": 1}, "portions are for a recipe"),
        ({"recipe_id": 1}, "exactly one of portions or grams"),
        ({"recipe_id": 1, "portions": 1, "grams": 100}, "exactly one of portions or grams"),
        ({"recipe_id": 1, "portions": 0}, "greater than 0"),
    ],
)
def test_log_item_validation(item, message):
    with pytest.raises(ValidationError, match=message):
        LogItem(**item)


def test_edit_portions_rescales_a_portions_entry(conn, pasta):
    entry = log(conn, {"recipe_id": pasta["id"], "portions": 0.5})["logged"][0]

    edited = diary.edit_entry(conn, entry["id"], portions=1, now=NOW)["entry"]

    assert edited["portions"] == 1
    assert db_entry(conn, entry["id"])["kcal"] == pytest.approx(POT["kcal"] / 2)


@pytest.mark.parametrize("portions", [0.25, 0.75, 1.25])
def test_quarter_portions_are_shown_to_two_decimals(conn, pasta, portions):
    """round(0.25, 1) is 0.2: portions on output keep two decimals, nutrients one."""
    entry = log(conn, {"recipe_id": pasta["id"], "portions": portions})["logged"][0]

    assert entry["portions"] == portions
    assert diary.get_day(conn, TODAY)["entries"][0]["portions"] == portions
    edited = diary.edit_entry(conn, entry["id"], portions=portions + 0.5, now=NOW)["entry"]
    assert edited["portions"] == portions + 0.5


def test_recipe_portions_are_shown_to_two_decimals(conn, capellini):
    recipe = recipes.save_recipe(
        conn, name="Капеліні", items=items((capellini, 225)), portions=2.25
    )

    assert recipe["portions"] == 2.25
    assert recipes.find_recipe(conn, "капеліні")[0]["portions"] == 2.25
    assert recipe["per_portion"]["kcal"] == 359.0


def test_edit_grams_on_a_portions_entry_and_portions_on_a_grams_entry_are_errors(conn, pasta):
    by_portions = log(conn, {"recipe_id": pasta["id"], "portions": 0.5})["logged"][0]
    by_grams = log(conn, {"recipe_id": pasta["id"], "grams": 300})["logged"][0]

    with pytest.raises(CaloriesError, match="logged in portions, not grams"):
        diary.edit_entry(conn, by_portions["id"], grams=200, now=NOW)
    with pytest.raises(CaloriesError, match="logged in grams, not portions"):
        diary.edit_entry(conn, by_grams["id"], portions=1, now=NOW)
    with pytest.raises(CaloriesError, match="not both"):
        diary.edit_entry(conn, by_grams["id"], grams=100, portions=1, now=NOW)


def test_update_cooked_weight_keeps_past_entries(conn, pasta):
    entry = log(conn, {"recipe_id": pasta["id"], "grams": 300})["logged"][0]

    updated = recipes.update_recipe(conn, pasta["id"], cooked_weight_g=1200)

    assert updated["cooked_weight_g"] == 1200
    assert updated["portions"] == 2  # Not passed: kept.
    assert updated["per_100g"]["kcal"] == round(POT["kcal"] * 100 / 1200, 1)
    assert db_entry(conn, entry["id"])["kcal"] == pytest.approx(POT["kcal"] * 300 / 1350)
    later = log(conn, {"recipe_id": pasta["id"], "grams": 300})["logged"][0]
    assert db_entry(conn, later["id"])["kcal"] == pytest.approx(POT["kcal"] * 300 / 1200)


def test_update_items_replaces_the_ingredient_list(conn, pasta, capellini, paste):
    entry = log(conn, {"recipe_id": pasta["id"], "portions": 1})["logged"][0]

    updated = recipes.update_recipe(
        conn, pasta["id"], items=items((capellini, 400), (paste, 100)), name="Капеліні з томатом"
    )

    assert [(item["food_id"], item["grams"]) for item in updated["items"]] == [
        (capellini, 400),
        (paste, 100),
    ]
    assert updated["name"] == "Капеліні з томатом"
    assert updated["totals"]["kcal"] == 359 * 4 + 82
    assert updated["totals"]["fat"] is None
    row = db_entry(conn, entry["id"])
    assert row["kcal"] == pytest.approx(POT["kcal"] / 2)  # The snapshot stays.
    assert row["name_snapshot"] == "Капеліні з фаршем"


def test_update_recipe_errors(conn, pasta, capellini):
    other = recipes.save_recipe(conn, name="Борщ", items=items((capellini, 100)), portions=4)

    with pytest.raises(CaloriesError, match="Nothing to change"):
        recipes.update_recipe(conn, pasta["id"])
    with pytest.raises(CaloriesError, match="No recipe with id 99"):
        recipes.update_recipe(conn, 99, portions=3)
    with pytest.raises(CaloriesError, match=f'Recipe {other["id"]} "Борщ" already has'):
        recipes.update_recipe(conn, pasta["id"], name="БОРЩ")
    with pytest.raises(CaloriesError, match="No food with id 99"):
        recipes.update_recipe(conn, pasta["id"], items=items((99, 10)))
    with pytest.raises(CaloriesError, match="portions must be between 0.1 and 100"):
        recipes.update_recipe(conn, pasta["id"], portions=0)
    assert len(recipes.get_recipe(conn, pasta["id"])["items"]) == 2  # Nothing was replaced.


def test_update_recipe_can_keep_its_own_name(conn, pasta):
    """Renaming to a different case of the same name is not a clash with itself."""
    assert recipes.update_recipe(conn, pasta["id"], name="капеліні з фаршем")["name"] == (
        "капеліні з фаршем"
    )


def test_find_recipe_matches_words_and_lists_all(conn, pasta, capellini):
    borshch = recipes.save_recipe(conn, name="Борщ", items=items((capellini, 100)), portions=4)

    assert [r["id"] for r in recipes.find_recipe(conn, "ФАРШ капел")] == [pasta["id"]]
    assert [r["id"] for r in recipes.find_recipe(conn, "борщ")] == [borshch["id"]]
    assert recipes.find_recipe(conn, "вареники") == []
    assert [r["name"] for r in recipes.find_recipe(conn)] == ["Борщ", "Капеліні з фаршем"]
    assert [r["name"] for r in recipes.find_recipe(conn, "  ")] == ["Борщ", "Капеліні з фаршем"]


def test_find_recipe_puts_an_exact_name_first(conn, capellini):
    long = recipes.save_recipe(conn, name="Бабусин борщ", items=items((capellini, 1)), portions=1)
    exact = recipes.save_recipe(conn, name="Борщ", items=items((capellini, 1)), portions=1)

    assert [r["id"] for r in recipes.find_recipe(conn, "борщ")] == [exact["id"], long["id"]]


def test_find_recipe_without_recipes_is_empty(conn):
    assert recipes.find_recipe(conn) == []


@pytest.mark.parametrize(
    "fields", [{"portions": math.inf}, {"portions": math.nan}, {"cooked_weight_g": math.inf}]
)
def test_save_and_update_recipe_reject_non_finite_amounts(conn, pasta, capellini, fields):
    """For direct callers: inf portions would make per_portion 0 kcal."""
    field = next(iter(fields))

    with pytest.raises(CaloriesError, match=f"{field} must be between"):
        recipes.save_recipe(conn, name="Пиріг", items=items((capellini, 100)), **fields)
    with pytest.raises(CaloriesError, match=f"{field} must be between"):
        recipes.update_recipe(conn, pasta["id"], **fields)

    assert conn.execute("SELECT count(*) FROM recipes").fetchone()[0] == 1
    assert recipes.get_recipe(conn, pasta["id"]) == pasta


def test_recipe_rejects_non_finite_ingredient_grams(conn, capellini):
    bad = [RecipeItem.model_construct(food_id=capellini, grams=math.inf)]

    with pytest.raises(CaloriesError, match="grams must be greater than 0 and at most 10000"):
        recipes.save_recipe(conn, name="Пиріг", items=bad, portions=1)
    assert conn.execute("SELECT count(*) FROM recipe_items").fetchone()[0] == 0


@pytest.mark.parametrize(
    "item",
    [
        {"portions": math.inf},
        {"portions": math.nan},
        {"grams": math.inf},
    ],
)
def test_log_rejects_non_finite_recipe_amounts(conn, pasta, item):
    """`model_construct` skips the pydantic checks, as a direct caller could."""
    bad = LogItem.model_construct(recipe_id=pasta["id"], **item)

    with pytest.raises(
        CaloriesError, match=f"{next(iter(item))} must be greater than 0 and at most"
    ):
        diary.log(conn, [bad], None, NOW)
    assert conn.execute("SELECT count(*) FROM entries").fetchone()[0] == 0


def test_edit_entry_rejects_non_finite_portions(conn, pasta):
    entry = log(conn, {"recipe_id": pasta["id"], "portions": 1})["logged"][0]

    with pytest.raises(CaloriesError, match="portions must be greater than 0 and at most 100"):
        diary.edit_entry(conn, entry["id"], portions=math.inf, now=NOW)
    assert db_entry(conn, entry["id"])["portions"] == 1


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"portions": 1e-308}, "portions must be between 0.1 and 100"),
        ({"portions": 100.5}, "portions must be between 0.1 and 100"),
        ({"cooked_weight_g": 0.5}, "cooked_weight_g must be between 1 and 100000"),
        ({"cooked_weight_g": 1e308}, "cooked_weight_g must be between 1 and 100000"),
    ],
)
def test_save_and_update_recipe_reject_out_of_range_amounts(
    conn, pasta, capellini, fields, message
):
    """Code review (medium): portions=1e-308 made per_portion inf and a logged portion an
    inf snapshot."""
    with pytest.raises(CaloriesError, match=message):
        recipes.save_recipe(conn, name="Пиріг", items=items((capellini, 100)), **fields)
    with pytest.raises(CaloriesError, match=message):
        recipes.update_recipe(conn, pasta["id"], **fields)

    assert conn.execute("SELECT count(*) FROM recipes").fetchone()[0] == 1
    assert recipes.get_recipe(conn, pasta["id"]) == pasta


def test_recipe_rejects_out_of_range_ingredient_grams(conn, capellini):
    bad = [RecipeItem.model_construct(food_id=capellini, grams=1e308)]

    with pytest.raises(CaloriesError, match="grams must be greater than 0 and at most 10000"):
        recipes.save_recipe(conn, name="Пиріг", items=bad, portions=1)
    assert conn.execute("SELECT count(*) FROM recipe_items").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ({"grams": 1e308}, "grams must be greater than 0 and at most 10000"),
        ({"portions": 1e308}, "portions must be greater than 0 and at most 100"),
    ],
)
def test_log_rejects_out_of_range_recipe_amounts(conn, pasta, item, message):
    """Code review (medium): 1e308 g of a 1350 g pasta pot gave an entry of 1.33e308 kcal,
    and two of them a day total of inf."""
    bad = LogItem.model_construct(recipe_id=pasta["id"], **item)

    with pytest.raises(CaloriesError, match=message):
        diary.log(conn, [bad], None, NOW)
    assert conn.execute("SELECT count(*) FROM entries").fetchone()[0] == 0


def test_recipe_boundary_amounts_are_accepted(conn, capellini):
    recipe = recipes.save_recipe(
        conn, name="Пиріг", items=items((capellini, 10000)), portions=0.1, cooked_weight_g=100000
    )
    entry = log(conn, {"recipe_id": recipe["id"], "portions": 100})["logged"][0]

    assert recipe["portions"] == 0.1
    assert recipe["cooked_weight_g"] == 100000
    assert entry["kcal"] == 359 * 100 * 1000  # The whole pot × 1000.
