"""The diary: logging eaten foods, correcting entries and day/week totals.

An entry keeps a snapshot of its name and nutrients for the eaten amount (not per 100 g),
taken when it is written: correcting the food later doesn't change past days. Nutrients are
`None` (NULL) when unknown, never 0. Output numbers have one decimal; the database keeps
full precision. Dates are Kyiv dates (`calories_mcp.dates`).
"""

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

from pydantic import BaseModel, Field, model_validator

from calories_mcp.dates import KYIV, diary_stamp, now_kyiv, today
from calories_mcp.errors import CaloriesError
from calories_mcp.library import MACROS, round1

WEEK_DAYS = 7


class LogItem(BaseModel):
    """One eaten food: grams, or servings of its `serving_g`."""

    food_id: int = Field(description="id from find_food or save_food")
    grams: float | None = Field(default=None, gt=0, description="Eaten amount in grams")
    servings: float | None = Field(
        default=None, gt=0, description="Eaten servings; only for a food with serving_g"
    )

    @model_validator(mode="after")
    def _one_amount(self) -> "LogItem":
        if (self.grams is None) == (self.servings is None):
            raise ValueError("give exactly one of grams or servings")
        return self


def scale(per_100g: float | None, grams: float) -> float | None:
    """The amount of a nutrient in `grams` of a food with `per_100g`; unknown stays unknown."""
    return None if per_100g is None else per_100g * grams / 100


def _check_not_future(day: date, now: datetime) -> None:
    if day > today(now):
        raise CaloriesError(f"{day.isoformat()} is in the future (Kyiv time)")


def _stamp(day: date | None, now: datetime, at: time | None = None) -> tuple[str, str]:
    """`(eaten_on, eaten_at)`: `now` for today; another day gets time `at` or now's Kyiv
    time of day."""
    if day is None or (day == today(now) and at is None):
        return diary_stamp(now)
    _check_not_future(day, now)
    at = at or now.astimezone(KYIV).time().replace(microsecond=0)
    return diary_stamp(datetime.combine(day, at, tzinfo=KYIV))


def _entry_out(row: sqlite3.Row) -> dict[str, Any]:
    out = {
        "id": row["id"],
        "date": row["eaten_on"],
        "time": row["eaten_at"][11:16],  # eaten_at is Kyiv time: "2026-12-13T08:30:00+02:00".
        "name": row["name_snapshot"],
        "grams": round1(row["grams"]),
        **{field: round1(row[field]) for field in MACROS},
    }
    if row["portions"] is not None:
        out["portions"] = round1(row["portions"])
    return out


def _get_entry(conn: sqlite3.Connection, entry_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        raise CaloriesError(f"No diary entry with id {entry_id}")
    return row


def log(
    conn: sqlite3.Connection,
    items: Sequence[LogItem],
    day: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write all `items` in one transaction for `day` (default today in Kyiv).

    A past day gets the current Kyiv time of day as `eaten_at`. Returns the written entries
    and the day's totals.
    """
    if not items:
        raise CaloriesError("Nothing to log: give at least one item")
    now = now or now_kyiv()
    eaten_on, eaten_at = _stamp(day, now)
    rows = []
    for item in items:
        food = conn.execute("SELECT * FROM foods WHERE id = ?", (item.food_id,)).fetchone()
        if food is None:
            raise CaloriesError(f"No food with id {item.food_id} in the library")
        grams = item.grams
        if grams is None:
            if food["serving_g"] is None:
                raise CaloriesError(
                    f'Food {food["id"]} "{food["name"]}" has no serving_g: log it in grams'
                )
            grams = item.servings * food["serving_g"]
        rows.append(
            (eaten_on, eaten_at, food["id"], grams, food["name"])
            + tuple(scale(food[field], grams) for field in MACROS)
        )
    with conn:
        ids = [
            conn.execute(
                "INSERT INTO entries (eaten_on, eaten_at, food_id, grams, name_snapshot, "
                f"{', '.join(MACROS)}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            ).lastrowid
            for row in rows
        ]
    logged = [_entry_out(_get_entry(conn, entry_id)) for entry_id in ids]
    return {"logged": logged, "day": get_day(conn, date.fromisoformat(eaten_on))}


def edit_entry(
    conn: sqlite3.Connection,
    entry_id: int,
    grams: float | None = None,
    day: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Change an entry's grams (its snapshot is rescaled proportionally, the food is not
    re-read) and/or move it to `day` (keeping its time of day). Returns the entry and its
    day's totals."""
    if grams is None and day is None:
        raise CaloriesError("Nothing to change: give grams or date")
    if grams is not None and grams <= 0:
        raise CaloriesError("grams must be greater than 0")
    now = now or now_kyiv()
    row = _get_entry(conn, entry_id)
    values: dict[str, Any] = {}
    if grams is not None:
        if row["grams"] is None:
            raise CaloriesError(f"Entry {entry_id} is logged in portions, not grams")
        factor = grams / row["grams"]
        values["grams"] = grams
        values.update(
            {field: None if row[field] is None else row[field] * factor for field in MACROS}
        )
    if day is not None:
        at = datetime.fromisoformat(row["eaten_at"]).time()
        values["eaten_on"], values["eaten_at"] = _stamp(day, now, at)
    with conn:
        assignments = ", ".join(f"{field} = ?" for field in values)
        conn.execute(f"UPDATE entries SET {assignments} WHERE id = ?", [*values.values(), entry_id])
    entry = _entry_out(_get_entry(conn, entry_id))
    return {"entry": entry, "day": get_day(conn, date.fromisoformat(entry["date"]))}


def delete_entry(conn: sqlite3.Connection, entry_id: int) -> dict[str, Any]:
    """Delete an entry; returns what was deleted and its day's totals after the delete."""
    entry = _entry_out(_get_entry(conn, entry_id))
    with conn:
        conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
    return {"deleted": entry, "day": get_day(conn, date.fromisoformat(entry["date"]))}


def _totals(rows: Sequence[sqlite3.Row]) -> dict[str, Any]:
    """Sums of the known values; `incomplete` counts entries with any nutrient unknown.

    Each entry is rounded as it is shown before summing, so a total equals the sum of the
    shown items exactly (instead of differing by up to 0.05 per item).
    """
    return {
        **{field: round1(sum(round1(row[field]) or 0 for row in rows)) for field in MACROS},
        "incomplete": sum(any(row[field] is None for field in MACROS) for row in rows),
    }


def _day_rows(conn: sqlite3.Connection, first: date, last: date) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM entries WHERE eaten_on BETWEEN ? AND ? ORDER BY eaten_at, id",
        (first.isoformat(), last.isoformat()),
    ).fetchall()


def get_day(conn: sqlite3.Connection, day: date) -> dict[str, Any]:
    """The day's entries in time order and its totals."""
    rows = _day_rows(conn, day, day)
    return {
        "date": day.isoformat(),
        "entries": [_entry_out(row) for row in rows],
        "totals": _totals(rows),
    }


def get_week(conn: sqlite3.Connection, end: date) -> dict[str, Any]:
    """Totals of each of the 7 days ending at `end`, and averages over the days with entries."""
    first = end - timedelta(days=WEEK_DAYS - 1)
    rows = _day_rows(conn, first, end)
    days = []
    for offset in range(WEEK_DAYS):
        day = (first + timedelta(days=offset)).isoformat()
        day_rows = [row for row in rows if row["eaten_on"] == day]
        days.append({"date": day, "entries": len(day_rows), **_totals(day_rows)})
    logged = [day for day in days if day["entries"]]
    average = {
        field: round1(sum(day[field] for day in logged) / len(logged)) if logged else None
        for field in MACROS
    }
    return {
        "start": first.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "average": {"days_with_entries": len(logged), **average},
    }
