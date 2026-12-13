"""The diary: log, edit, delete, day and week totals (temporary database, synthetic foods)."""

import math
from datetime import UTC, date, datetime

import pytest
from helpers import NOW, TODAY, log
from pydantic import ValidationError

from calories_mcp import diary, library
from calories_mcp.diary import LogItem
from calories_mcp.errors import CaloriesError


@pytest.fixture
def granola(conn):
    return library.save_food(
        conn,
        name="Гранола",
        kcal=437.0,
        protein=9.5,
        fat=18.0,
        carbs=58.0,
        source="label",
        serving_g=40.0,
    )["id"]


@pytest.fixture
def yogurt(conn):
    return library.save_food(
        conn, name="Йогурт 2%", kcal=63.3, protein=4.7, fat=2.0, carbs=6.6, source="label"
    )["id"]


def test_granola_and_yogurt_match_per_100g_math(conn, granola, yogurt):
    """BACKLOG A3: 100 g granola + 200 g yogurt within ±1 of the per-100 g math."""
    result = log(conn, {"food_id": granola, "grams": 100}, {"food_id": yogurt, "grams": 200})

    first, second = result["logged"]
    expected_first = {"kcal": 437.0, "protein": 9.5, "fat": 18.0, "carbs": 58.0}
    expected_second = {"kcal": 126.6, "protein": 9.4, "fat": 4.0, "carbs": 13.2}
    for entry, expected in ((first, expected_first), (second, expected_second)):
        for field, value in expected.items():
            assert abs(entry[field] - value) <= 1
    assert first["name"] == "Гранола"
    assert first["grams"] == 100
    assert (first["date"], first["time"]) == ("2026-12-13", "10:00")
    totals = result["day"]["totals"]
    assert totals["kcal"] == pytest.approx(563.6)
    assert totals["incomplete"] == 0


def test_day_total_equals_sum_of_items(conn, granola, yogurt):
    log(conn, {"food_id": granola, "grams": 55.5}, {"food_id": yogurt, "grams": 173})
    log(conn, {"food_id": yogurt, "grams": 91.7})

    day = diary.get_day(conn, TODAY)

    assert len(day["entries"]) == 3
    for field in library.MACROS:
        items = sum(entry[field] for entry in day["entries"])
        assert day["totals"][field] == round(items, 1)  # Exactly what the owner sees summed.


def test_full_precision_is_kept_in_the_database(conn, yogurt):
    log(conn, {"food_id": yogurt, "grams": 33})

    assert conn.execute("SELECT kcal FROM entries").fetchone()[0] == pytest.approx(20.889)


def test_updating_a_food_does_not_change_past_entries(conn, granola):
    log(conn, {"food_id": granola, "grams": 100})

    library.update_food(conn, granola, {"name": "Гранола медова", "kcal": 500.0})

    entry = diary.get_day(conn, TODAY)["entries"][0]
    assert (entry["name"], entry["kcal"]) == ("Гранола", 437.0)
    new = log(conn, {"food_id": granola, "grams": 100})["logged"][0]
    assert (new["name"], new["kcal"]) == ("Гранола медова", 500.0)


def test_servings_use_serving_g(conn, granola):
    entry = log(conn, {"food_id": granola, "servings": 1.5})["logged"][0]

    assert entry["grams"] == 60
    assert entry["kcal"] == pytest.approx(262.2)


def test_servings_without_serving_g_is_an_error(conn, yogurt):
    with pytest.raises(CaloriesError, match="has no serving_g"):
        log(conn, {"food_id": yogurt, "servings": 1})


@pytest.mark.parametrize(
    "item", [{"food_id": 1}, {"food_id": 1, "grams": 10, "servings": 1}, {"food_id": 1, "grams": 0}]
)
def test_an_item_needs_exactly_one_positive_amount(item):
    with pytest.raises(ValidationError):
        LogItem(**item)


def test_log_is_one_transaction(conn, granola):
    """An unknown food in the list writes nothing, not even the valid items before it."""
    with pytest.raises(CaloriesError, match="No food with id 99"):
        log(conn, {"food_id": granola, "grams": 100}, {"food_id": 99, "grams": 100})

    assert conn.execute("SELECT count(*) FROM entries").fetchone()[0] == 0


def test_unknown_macro_counts_as_incomplete(conn, granola):
    unknown = library.save_food(
        conn, name="Хліб", kcal=250.0, protein=None, fat=None, carbs=48.0, source="estimate"
    )["id"]

    result = log(conn, {"food_id": granola, "grams": 100}, {"food_id": unknown, "grams": 50})

    assert result["logged"][1]["protein"] is None
    assert result["day"]["totals"] == {
        "kcal": 562.0,
        "protein": 9.5,
        "fat": 18.0,
        "carbs": 82.0,
        "incomplete": 1,
    }


def test_log_for_a_past_date_uses_the_current_kyiv_time(conn, granola):
    entry = log(conn, {"food_id": granola, "grams": 10}, day=date(2026, 12, 10))["logged"][0]

    assert (entry["date"], entry["time"]) == ("2026-12-10", "10:00")
    row = conn.execute("SELECT eaten_at FROM entries").fetchone()
    assert row[0] == "2026-12-10T10:00:00+02:00"


def test_log_for_a_past_date_across_dst_uses_that_days_offset(conn, granola):
    log(conn, {"food_id": granola, "grams": 10}, day=date(2026, 7, 1))

    assert conn.execute("SELECT eaten_at FROM entries").fetchone()[0] == (
        "2026-07-01T10:00:00+03:00"
    )


def test_log_for_a_future_date_is_an_error(conn, granola):
    with pytest.raises(CaloriesError, match="future"):
        log(conn, {"food_id": granola, "grams": 10}, day=date(2026, 12, 14))


def test_late_evening_utc_is_the_next_kyiv_day(conn, granola):
    late = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)  # 00:30 on 13.12 in Kyiv.

    entry = log(conn, {"food_id": granola, "grams": 10}, now=late)["logged"][0]

    assert (entry["date"], entry["time"]) == ("2026-12-13", "00:30")


def test_edit_grams_rescales_the_snapshot(conn, granola):
    entry = log(conn, {"food_id": granola, "grams": 100})["logged"][0]
    library.update_food(conn, granola, {"kcal": 800.0})  # Not re-read by the edit.

    edited = diary.edit_entry(conn, entry["id"], grams=50, now=NOW)

    assert edited["entry"]["grams"] == 50
    assert edited["entry"]["kcal"] == pytest.approx(218.5)
    assert edited["entry"]["protein"] == pytest.approx(4.8)  # 4.75 stored, rounded on output.
    assert edited["day"]["totals"]["kcal"] == pytest.approx(218.5)


def test_edit_grams_keeps_unknown_values_unknown(conn):
    food = library.save_food(
        conn, name="Хліб", kcal=250.0, protein=None, fat=None, carbs=None, source="estimate"
    )["id"]
    entry = log(conn, {"food_id": food, "grams": 100})["logged"][0]

    edited = diary.edit_entry(conn, entry["id"], grams=200, now=NOW)["entry"]

    assert (edited["kcal"], edited["protein"]) == (500.0, None)


def test_edit_date_moves_the_entry_and_keeps_its_time(conn, granola):
    entry = log(conn, {"food_id": granola, "grams": 100})["logged"][0]

    moved = diary.edit_entry(conn, entry["id"], day=date(2026, 12, 12), now=NOW)

    assert (moved["entry"]["date"], moved["entry"]["time"]) == ("2026-12-12", "10:00")
    assert diary.get_day(conn, TODAY)["entries"] == []
    assert [e["id"] for e in diary.get_day(conn, date(2026, 12, 12))["entries"]] == [entry["id"]]


def test_edit_entry_errors(conn, granola):
    entry = log(conn, {"food_id": granola, "grams": 100})["logged"][0]

    with pytest.raises(CaloriesError, match="No diary entry with id 99"):
        diary.edit_entry(conn, 99, grams=10, now=NOW)
    with pytest.raises(CaloriesError, match="Nothing to change"):
        diary.edit_entry(conn, entry["id"], now=NOW)
    with pytest.raises(CaloriesError, match="future"):
        diary.edit_entry(conn, entry["id"], day=date(2026, 12, 20), now=NOW)


def test_delete_then_get_day(conn, granola, yogurt):
    first, second = log(
        conn, {"food_id": granola, "grams": 100}, {"food_id": yogurt, "grams": 100}
    )["logged"]

    result = diary.delete_entry(conn, first["id"])

    assert result["deleted"]["id"] == first["id"]
    day = diary.get_day(conn, TODAY)
    assert [entry["id"] for entry in day["entries"]] == [second["id"]]
    assert day["totals"]["kcal"] == pytest.approx(63.3)
    with pytest.raises(CaloriesError, match=f"No diary entry with id {first['id']}"):
        diary.delete_entry(conn, first["id"])


def test_get_day_orders_by_time_and_shows_empty_days(conn, granola):
    log(conn, {"food_id": granola, "grams": 20}, now=datetime(2026, 12, 13, 15, 0, tzinfo=UTC))
    log(conn, {"food_id": granola, "grams": 10}, now=datetime(2026, 12, 13, 6, 0, tzinfo=UTC))

    day = diary.get_day(conn, TODAY)

    assert [(e["time"], e["grams"]) for e in day["entries"]] == [("08:00", 10), ("17:00", 20)]
    assert diary.get_day(conn, date(2026, 12, 1)) == {
        "date": "2026-12-01",
        "entries": [],
        "totals": {"kcal": 0, "protein": 0, "fat": 0, "carbs": 0, "incomplete": 0},
    }


def test_get_week_totals_and_averages_over_days_with_entries(conn, granola, yogurt):
    log(conn, {"food_id": granola, "grams": 100})  # 13.12: 437 kcal.
    log(conn, {"food_id": yogurt, "grams": 100}, day=date(2026, 12, 11))  # 63.3
    log(conn, {"food_id": yogurt, "grams": 100}, day=date(2026, 12, 11))  # 63.3
    log(conn, {"food_id": granola, "grams": 10}, day=date(2026, 12, 7))  # First day: 43.7.
    log(conn, {"food_id": granola, "grams": 1000}, day=date(2026, 12, 6))  # Outside the week.

    week = diary.get_week(conn, TODAY)

    assert (week["start"], week["end"]) == ("2026-12-07", "2026-12-13")
    assert [day["date"] for day in week["days"]] == [f"2026-12-{d:02}" for d in range(7, 14)]
    by_date = {day["date"]: day for day in week["days"]}
    assert by_date["2026-12-07"]["kcal"] == pytest.approx(43.7)
    assert by_date["2026-12-11"]["kcal"] == pytest.approx(126.6)
    assert by_date["2026-12-11"]["entries"] == 2
    assert by_date["2026-12-12"] == {
        "date": "2026-12-12",
        "entries": 0,
        "kcal": 0,
        "protein": 0,
        "fat": 0,
        "carbs": 0,
        "incomplete": 0,
    }
    assert week["average"]["days_with_entries"] == 3
    assert week["average"]["kcal"] == pytest.approx((437 + 126.6 + 43.7) / 3, abs=0.05)


def test_get_week_uses_kyiv_dates(conn, granola):
    """An entry at 00:30 Kyiv on 14.12 (22:30 UTC on 13.12) belongs to the week ending 14.12."""
    late = datetime(2026, 12, 13, 22, 30, tzinfo=UTC)
    log(conn, {"food_id": granola, "grams": 100}, now=late)

    assert sum(day["entries"] for day in diary.get_week(conn, date(2026, 12, 13))["days"]) == 0
    assert diary.get_week(conn, date(2026, 12, 14))["days"][-1]["entries"] == 1


def test_get_week_without_entries_has_no_averages(conn):
    week = diary.get_week(conn, TODAY)

    assert week["average"] == {
        "days_with_entries": 0,
        "days_incomplete": 0,
        "kcal": None,
        "protein": None,
        "fat": None,
        "carbs": None,
    }


def test_a_nutrient_unknown_on_every_entry_has_no_total_and_no_average(conn, granola):
    """Code review: protein unknown on all of a day's entries was shown as 0 eaten."""
    bread = library.save_food(
        conn, name="Хліб", kcal=250.0, protein=None, fat=None, carbs=48.0, source="estimate"
    )["id"]
    log(conn, {"food_id": bread, "grams": 100})  # 13.12: protein and fat unknown.
    log(conn, {"food_id": granola, "grams": 100}, day=date(2026, 12, 12))  # 12.12: all known.

    totals = diary.get_day(conn, TODAY)["totals"]
    week = diary.get_week(conn, TODAY)

    assert totals == {"kcal": 250.0, "protein": None, "fat": None, "carbs": 48.0, "incomplete": 1}
    assert week["days"][-1]["protein"] is None
    assert week["average"] == {
        "days_with_entries": 2,
        "days_incomplete": 1,
        "kcal": pytest.approx((250 + 437) / 2, abs=0.05),
        "protein": 9.5,  # Over 12.12 only: 13.12 has no known protein.
        "fat": 18.0,
        "carbs": pytest.approx((48 + 58) / 2),
    }


def test_moving_an_entry_to_today_never_puts_it_in_the_future(conn, granola):
    """Code review: yesterday's 21:00 dinner moved to today at 10:00 kept 21:00."""
    evening = datetime(2026, 12, 12, 19, 0, tzinfo=UTC)  # 21:00 on 12.12 in Kyiv.
    entry = log(conn, {"food_id": granola, "grams": 100}, now=evening)["logged"][0]

    moved = diary.edit_entry(conn, entry["id"], day=TODAY, now=NOW)["entry"]

    assert (moved["date"], moved["time"]) == ("2026-12-13", "10:00")
    row = conn.execute("SELECT eaten_at FROM entries").fetchone()
    assert row[0] == "2026-12-13T10:00:00+02:00"


def test_moving_an_earlier_entry_to_today_keeps_its_time(conn, granola):
    morning = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)  # 08:00 on 12.12 in Kyiv.
    entry = log(conn, {"food_id": granola, "grams": 100}, now=morning)["logged"][0]

    moved = diary.edit_entry(conn, entry["id"], day=TODAY, now=NOW)["entry"]

    assert (moved["date"], moved["time"]) == ("2026-12-13", "08:00")


@pytest.mark.parametrize("item", [{"grams": math.inf}, {"grams": math.nan}, {"servings": math.inf}])
def test_log_rejects_non_finite_food_amounts(conn, granola, item):
    """`model_construct` skips the pydantic checks, as a direct caller could."""
    bad = LogItem.model_construct(food_id=granola, **item)

    with pytest.raises(
        CaloriesError, match=f"{next(iter(item))} must be greater than 0 and at most"
    ):
        diary.log(conn, [bad], None, NOW)
    assert diary.get_day(conn, TODAY)["entries"] == []


@pytest.mark.parametrize("grams", [math.inf, math.nan])
def test_edit_entry_rejects_non_finite_grams(conn, granola, grams):
    entry = log(conn, {"food_id": granola, "grams": 100})["logged"][0]

    with pytest.raises(CaloriesError, match="grams must be greater than 0 and at most 10000"):
        diary.edit_entry(conn, entry["id"], grams=grams, now=NOW)
    assert diary.get_day(conn, TODAY)["entries"] == [entry]


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ({"grams": 1e308}, "grams must be greater than 0 and at most 10000"),
        ({"grams": 10000.1}, "grams must be greater than 0 and at most 10000"),
        ({"servings": 100.1}, "servings must be greater than 0 and at most 100"),
    ],
)
def test_log_rejects_out_of_range_food_amounts(conn, granola, item, message):
    """Code review (medium): finite 1e308 g overflowed the day total to inf."""
    bad = LogItem.model_construct(food_id=granola, **item)

    with pytest.raises(CaloriesError, match=message):
        diary.log(conn, [bad], None, NOW)
    assert diary.get_day(conn, TODAY)["entries"] == []


def test_edit_entry_rejects_out_of_range_grams(conn, granola):
    entry = log(conn, {"food_id": granola, "grams": 100})["logged"][0]

    with pytest.raises(CaloriesError, match="grams must be greater than 0 and at most 10000"):
        diary.edit_entry(conn, entry["id"], grams=1e308, now=NOW)
    assert diary.get_day(conn, TODAY)["entries"] == [entry]


def test_boundary_food_amounts_are_accepted(conn, granola):
    entries = log(conn, {"food_id": granola, "grams": 10000})["logged"]

    assert entries[0]["grams"] == 10000
