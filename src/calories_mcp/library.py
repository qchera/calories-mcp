"""The personal food library: saving, correcting and finding foods (per 100 g).

Plain functions taking an open connection; a write runs in one transaction (`with conn:`).
A nutrient the owner doesn't know is `None` (NULL), never 0.

Search matches `normalize_key()` keys computed in Python: SQLite's lower() and NOCASE fold
ASCII only, so a `food_key()` SQL function is registered on the connection for name and
brand, and aliases are stored as keys already. The food's own name is not stored as an
alias: a renamed food would keep its old name as a stale alias.
"""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from calories_mcp.errors import CaloriesError
from calories_mcp.text import normalize_barcode, normalize_key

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


@dataclass(frozen=True)
class Range:
    """Realistic domain bounds of one input: `low < value <= high` when `low_open`, else
    `low <= value <= high`.

    Inputs only (stored rows are not re-checked): a finite but huge amount (1e308 g) or a
    tiny divisor (portions 1e-308) overflowed computed values to inf, which is not valid
    JSON. inf and NaN are out of every range. `field_kwargs` puts the same bounds into a
    pydantic `Field`, so the tool's input schema shows them to the model.
    """

    low: float
    high: float
    low_open: bool = False

    def contains(self, value: float) -> bool:
        """True when `value` is inside the range; inf and NaN never are."""
        inside = self.low < value if self.low_open else self.low <= value
        return inside and value <= self.high

    def check(self, field: str, value: float | None) -> None:
        """A CaloriesError when `value` (None = not given) is outside the range."""
        if value is not None and not self.contains(value):
            raise CaloriesError(f"{field} must be {self}")

    def __str__(self) -> str:
        if self.low_open:
            return f"greater than {self.low:g} and at most {self.high:g}"
        return f"between {self.low:g} and {self.high:g}"

    def field_kwargs(self) -> dict[str, Any]:
        low = {"gt": self.low} if self.low_open else {"ge": self.low}
        return {**low, "le": self.high, "allow_inf_nan": False}


# Per 100 g: pure fats are the most energy-dense foods, ~902 kcal (USDA: lard, beef tallow,
# cod liver oil), so 1000 kcal leaves headroom; a macro can't exceed 100 g.
KCAL = Range(0, 1000)
MACRO_G = Range(0, 100)
NUTRIENT_RANGES = {"kcal": KCAL, "protein": MACRO_G, "fat": MACRO_G, "carbs": MACRO_G}
SERVING_G = Range(0, 5000, low_open=True)
# Eaten grams (of a food or a cooked dish) and an ingredient's grams in the pot: up to 10 kg,
# so an entry is at most 10000 g × 1000 kcal / 100 g = 100000 kcal.
GRAMS = Range(0, 10000, low_open=True)
SERVINGS = Range(0, 100, low_open=True)
PORTIONS = Range(0, 100, low_open=True)  # Eaten portions.
# How many portions a pot makes: a lower bound, so per_portion (totals / portions) can't explode.
RECIPE_PORTIONS = Range(0.1, 100)
COOKED_WEIGHT_G = Range(1, 100000)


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


def clean_text(text: str | None) -> str | None:
    """Trimmed text, or None for missing or blank."""
    if text is None:
        return None
    text = text.strip()
    return text or None


def _check_values(values: dict[str, Any]) -> None:
    if "name" in values and values["name"] is None:
        raise CaloriesError("A name can't be empty")
    for field, bounds in (*NUTRIENT_RANGES.items(), ("serving_g", SERVING_G)):
        bounds.check(field, values.get(field))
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
        "name": clean_text(name),
        "brand": clean_text(brand),
        "barcode": normalize_barcode(barcode),
        "kcal": kcal,
        "protein": protein,
        "fat": fat,
        "carbs": carbs,
        "serving_g": serving_g,
        "source": source,
        "source_ref": clean_text(source_ref),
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
    for field in ("name", "brand", "source_ref"):
        if field in values:
            values[field] = clean_text(values[field])  # A blank name becomes None: rejected below.
    if "barcode" in values:
        values["barcode"] = normalize_barcode(values["barcode"])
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
    """Foods matching `barcode` exactly (as `normalize_barcode()` digits), else every word of `query` (as a `normalize_key()`
    substring) in the name, brand or aliases. Exact name/alias matches and verified foods
    come first; at most `FIND_LIMIT`. No match is an empty list, not an error."""
    barcode = normalize_barcode(barcode)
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
