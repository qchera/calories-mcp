"""The personal food library: saving, correcting and finding foods (per 100 g).

Plain functions taking an open connection; a write runs in one transaction (`with conn:`).
A nutrient the owner doesn't know is `None` (NULL), never 0.

Search matches `normalize_key()` keys computed in Python: SQLite's lower() and NOCASE fold
ASCII only, so a `food_key()` SQL function is registered on the connection for name and
brand, and aliases are stored as keys already. The food's own name is not stored as an
alias: a renamed food would keep its old name as a stale alias.
"""

import math
import sqlite3
from collections.abc import Iterable
from typing import Any, Literal, get_args

from calories_mcp.errors import CaloriesError
from calories_mcp.text import normalize_key

MACROS = ("kcal", "protein", "fat", "carbs")
Source = Literal["off", "usda", "label", "estimate"]
SOURCES: tuple[str, ...] = get_args(Source)
# Columns update_food may change, besides aliases.
EDITABLE = ("name", "brand", "barcode", *MACROS, "serving_g", "source", "source_ref", "verified")
FIND_LIMIT = 10

Nutrients = dict[str, float | None]


def round1(value: float | None) -> float | None:
    """A number for output: one decimal; the database keeps full precision."""
    return None if value is None else round(value, 1)


def round_portions(value: float | None) -> float | None:
    """Portions for output: two decimals, so a quarter portion shows as 0.25, not 0.2."""
    return None if value is None else round(value, 2)


def check_finite(field: str, value: float | None) -> None:
    """A CaloriesError for inf or NaN: they pass `> 0` / `>= 0` checks (or are stored as
    NULL) and would make every total inf."""
    if value is not None and not math.isfinite(value):
        raise CaloriesError(f"{field} must be a finite number")


def macros(row: sqlite3.Row) -> Nutrients:
    """The `MACROS` columns of a food, ingredient or entry row."""
    return {field: row[field] for field in MACROS}


def scaled(nutrients: Nutrients, factor: float) -> Nutrients:
    """`nutrients` × `factor` (`grams / 100` for a per-100 g food); unknown stays unknown."""
    return {field: None if value is None else value * factor for field, value in nutrients.items()}


def words_condition(column: str, key: str) -> tuple[str, dict[str, str]]:
    """SQL true when every word of `key` (a `normalize_key()` key) is a substring of the
    SQL expression `column`, and its named parameters (`:w0`, `:w1`, ...)."""
    words = key.split(" ")
    sql = " AND ".join(f"instr({column}, :w{i}) > 0" for i in range(len(words)))
    return sql, {f"w{i}": word for i, word in enumerate(words)}


def _food_key(text: str | None) -> str | None:
    """`normalize_key()` for SQL: NULL or blank text gives NULL instead of an error."""
    if text is None or not text.strip():
        return None
    return normalize_key(text)


def _register_food_key(conn: sqlite3.Connection) -> None:
    conn.create_function("food_key", 1, _food_key, deterministic=True)


def _clean(text: str | None) -> str | None:
    """Trimmed text, or None for missing or blank."""
    if text is None:
        return None
    text = text.strip()
    return text or None


def _check_values(values: dict[str, Any]) -> None:
    if "name" in values and values["name"] is None:
        raise CaloriesError("A name can't be empty")
    for field in (*MACROS, "serving_g"):
        check_finite(field, values.get(field))
    for field in MACROS:
        if values.get(field) is not None and values[field] < 0:
            raise CaloriesError(f"{field} can't be negative")
    if values.get("serving_g") is not None and values["serving_g"] <= 0:
        raise CaloriesError("serving_g must be greater than 0")
    if "source" in values and values["source"] not in SOURCES:
        raise CaloriesError(f"source must be one of {', '.join(SOURCES)}")


def _check_barcode_free(conn: sqlite3.Connection, barcode: str | None, food_id: int | None) -> None:
    if barcode is None:
        return
    row = conn.execute(
        "SELECT id, name FROM foods WHERE barcode = ? AND id IS NOT ?", (barcode, food_id)
    ).fetchone()
    if row:
        raise CaloriesError(
            f'Barcode {barcode} is already saved as food {row["id"]} "{row["name"]}"; '
            "use update_food to correct that food"
        )


def _alias_keys(aliases: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(normalize_key(alias) for alias in aliases))


def food_row(conn: sqlite3.Connection, food_id: int) -> sqlite3.Row:
    """The food's database row; an unknown id is a CaloriesError."""
    row = conn.execute("SELECT * FROM foods WHERE id = ?", (food_id,)).fetchone()
    if row is None:
        raise CaloriesError(f"No food with id {food_id} in the library")
    return row


def get_food(conn: sqlite3.Connection, food_id: int) -> dict[str, Any]:
    """The food as returned to the model: per-100 g macros, serving, source and aliases."""
    return _food_out(conn, food_row(conn, food_id))


def _food_out(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    aliases = [
        alias
        for (alias,) in conn.execute(
            "SELECT alias FROM food_aliases WHERE food_id = ? ORDER BY alias", (row["id"],)
        )
    ]
    return {
        "id": row["id"],
        "name": row["name"],
        "brand": row["brand"],
        "barcode": row["barcode"],
        "per_100g": {field: round1(row[field]) for field in MACROS},
        "serving_g": round1(row["serving_g"]),
        "source": row["source"],
        "source_ref": row["source_ref"],
        "verified": bool(row["verified"]),
        "aliases": aliases,
    }


def save_food(
    conn: sqlite3.Connection,
    *,
    name: str,
    kcal: float | None,
    protein: float | None,
    fat: float | None,
    carbs: float | None,
    source: str,
    brand: str | None = None,
    barcode: str | None = None,
    serving_g: float | None = None,
    source_ref: str | None = None,
    verified: bool = False,
    aliases: Iterable[str] = (),
) -> dict[str, Any]:
    """Add a food (nutrients per 100 g) with its aliases; a taken barcode is an error."""
    values = {
        "name": _clean(name),
        "brand": _clean(brand),
        "barcode": _clean(barcode),
        "kcal": kcal,
        "protein": protein,
        "fat": fat,
        "carbs": carbs,
        "serving_g": serving_g,
        "source": source,
        "source_ref": _clean(source_ref),
        "verified": int(verified),
    }
    _check_values(values)
    keys = _alias_keys(aliases)
    with conn:
        _check_barcode_free(conn, values["barcode"], None)
        cursor = conn.execute(
            f"INSERT INTO foods ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
            list(values.values()),
        )
        food_id = cursor.lastrowid
        conn.executemany(
            "INSERT INTO food_aliases (food_id, alias) VALUES (?, ?)",
            [(food_id, key) for key in keys],
        )
    return get_food(conn, food_id)


def update_food(
    conn: sqlite3.Connection,
    food_id: int,
    changes: dict[str, Any],
    add_aliases: Iterable[str] = (),
    remove_aliases: Iterable[str] = (),
) -> dict[str, Any]:
    """Change the given columns of a food and add/remove aliases; diary entries keep their
    snapshot. `changes` holds only the columns to change (a None value is not "unknown" here,
    it's skipped)."""
    unknown = set(changes) - set(EDITABLE)
    if unknown:
        raise ValueError(f"update_food can't change {sorted(unknown)}")  # A programming error.
    values = {field: value for field, value in changes.items() if value is not None}
    for field in ("name", "brand", "barcode", "source_ref"):
        if field in values:
            values[field] = _clean(values[field])  # A blank name becomes None: rejected below.
    if "verified" in values:
        values["verified"] = int(values["verified"])
    add_keys, remove_keys = _alias_keys(add_aliases), _alias_keys(remove_aliases)
    if not values and not add_keys and not remove_keys:
        raise CaloriesError("Nothing to change: give at least one field or alias")
    _check_values(values)
    food_row(conn, food_id)  # Unknown id -> CaloriesError.
    with conn:
        if values:
            _check_barcode_free(conn, values.get("barcode"), food_id)
            assignments = ", ".join(f"{field} = ?" for field in values)
            conn.execute(
                f"UPDATE foods SET {assignments} WHERE id = ?", [*values.values(), food_id]
            )
        conn.executemany(
            "DELETE FROM food_aliases WHERE food_id = ? AND alias = ?",
            [(food_id, key) for key in remove_keys],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO food_aliases (food_id, alias) VALUES (?, ?)",
            [(food_id, key) for key in add_keys],
        )
    return get_food(conn, food_id)


def find_food(
    conn: sqlite3.Connection, query: str | None = None, barcode: str | None = None
) -> list[dict[str, Any]]:
    """Foods matching `barcode` exactly, else every word of `query` (as a `normalize_key()`
    substring) in the name, brand or aliases. Exact name/alias matches and verified foods
    come first; at most `FIND_LIMIT`. No match is an empty list, not an error."""
    barcode = _clean(barcode)
    if barcode is not None:
        row = conn.execute("SELECT * FROM foods WHERE barcode = ?", (barcode,)).fetchone()
        if row is not None or query is None:
            return [] if row is None else [_food_out(conn, row)]
    if query is None or not query.strip():
        raise CaloriesError("Give a query (food name) or a barcode")
    key = normalize_key(query)
    _register_food_key(conn)
    condition, params = words_condition("h.text", key)
    rows = conn.execute(
        f"""
        WITH haystack AS (
            SELECT f.id,
                   food_key(f.name) || ' ' || coalesce(food_key(f.brand), '') || ' '
                   || coalesce((SELECT group_concat(a.alias, ' ') FROM food_aliases a
                                WHERE a.food_id = f.id), '') AS text,
                   food_key(f.name) = :key
                   OR EXISTS (SELECT 1 FROM food_aliases a
                              WHERE a.food_id = f.id AND a.alias = :key) AS exact
            FROM foods f
        )
        SELECT f.* FROM foods f JOIN haystack h ON h.id = f.id
        WHERE {condition}
        ORDER BY h.exact DESC, f.verified DESC, f.name, f.id
        LIMIT {FIND_LIMIT}
        """,
        {"key": key, **params},
    ).fetchall()
    return [_food_out(conn, row) for row in rows]
