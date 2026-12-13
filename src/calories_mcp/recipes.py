"""Recipes: dishes made of library foods, logged by portion or by grams of the cooked dish.

Plain functions taking an open connection; a write runs in one transaction (`with conn:`).
A recipe keeps its ingredients (food, grams) and at least one of `portions` (how many
portions the pot makes) and `cooked_weight_g` (the weight of the cooked dish). Its nutrients
are computed from the foods when read, never stored: a nutrient unknown (NULL) in any
ingredient is unknown for the whole dish, never 0. Diary entries keep their own snapshot, so
changing a recipe doesn't change past days.
"""

import sqlite3
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

from calories_mcp.errors import CaloriesError
from calories_mcp.library import (
    MACROS,
    Nutrients,
    check_finite,
    food_row,
    macros,
    round1,
    round_portions,
    scaled,
    words_condition,
)
from calories_mcp.text import normalize_key

FIND_LIMIT = 50


class RecipeItem(BaseModel):
    """One ingredient: a library food and its raw grams in the whole pot."""

    food_id: int = Field(description="id from find_food or save_food")
    grams: float = Field(
        gt=0, allow_inf_nan=False, description="Grams of this food in the whole pot"
    )


def recipe_row(conn: sqlite3.Connection, recipe_id: int) -> sqlite3.Row:
    """The recipe's database row; an unknown id is a CaloriesError."""
    row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    if row is None:
        raise CaloriesError(f"No recipe with id {recipe_id}")
    return row


def _item_rows(conn: sqlite3.Connection, recipe_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"""
        SELECT ri.food_id, ri.grams, f.name, {", ".join(f"f.{field}" for field in MACROS)}
        FROM recipe_items ri JOIN foods f ON f.id = ri.food_id
        WHERE ri.recipe_id = ? ORDER BY ri.id
        """,
        (recipe_id,),
    ).fetchall()


def _sum_all(values: Sequence[float | None]) -> float | None:
    """The sum, or None if any value is unknown: a dish with an unknown part is unknown."""
    return None if any(value is None for value in values) else sum(values)


def _item_nutrients(item: sqlite3.Row) -> Nutrients:
    """Nutrients of one ingredient row's grams, at full precision."""
    return scaled(macros(item), item["grams"] / 100)


def _sum_items(amounts: Sequence[Nutrients]) -> Nutrients:
    """The whole pot from its ingredients' nutrients; None where any ingredient's is unknown."""
    return {field: _sum_all([amount[field] for amount in amounts]) for field in MACROS}


def recipe_totals(conn: sqlite3.Connection, recipe_id: int) -> Nutrients:
    """Nutrients of the whole pot at full precision; None where any ingredient's is unknown."""
    return _sum_items([_item_nutrients(item) for item in _item_rows(conn, recipe_id)])


def _rounded(values: Nutrients) -> Nutrients:
    return {field: round1(value) for field, value in values.items()}


def get_recipe(conn: sqlite3.Connection, recipe_id: int) -> dict[str, Any]:
    """The recipe as returned to the model: ingredients with their nutrients, the whole
    pot's totals, per portion (if `portions`) and per 100 g (if `cooked_weight_g`)."""
    return _recipe_out(conn, recipe_row(conn, recipe_id))


def _recipe_out(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    items = _item_rows(conn, row["id"])
    amounts = [_item_nutrients(item) for item in items]
    totals = _sum_items(amounts)
    portions, cooked = row["portions"], row["cooked_weight_g"]
    return {
        "id": row["id"],
        "name": row["name"],
        "portions": round_portions(portions),
        "cooked_weight_g": round1(cooked),
        "items": [
            {
                "food_id": item["food_id"],
                "name": item["name"],
                "grams": round1(item["grams"]),
                **_rounded(amount),
            }
            for item, amount in zip(items, amounts, strict=True)
        ],
        "totals": _rounded(totals),
        "per_portion": None if portions is None else _rounded(scaled(totals, 1 / portions)),
        "per_100g": None if cooked is None else _rounded(scaled(totals, 100 / cooked)),
    }


def _check_amounts(portions: float | None, cooked_weight_g: float | None) -> None:
    check_finite("portions", portions)
    check_finite("cooked_weight_g", cooked_weight_g)
    if portions is not None and portions <= 0:
        raise CaloriesError("portions must be greater than 0")
    if cooked_weight_g is not None and cooked_weight_g <= 0:
        raise CaloriesError("cooked_weight_g must be greater than 0")


def _check_items(conn: sqlite3.Connection, items: Sequence[RecipeItem]) -> None:
    if not items:
        raise CaloriesError("A recipe needs at least one ingredient")
    seen: set[int] = set()
    for item in items:
        food = food_row(conn, item.food_id)  # Unknown id -> CaloriesError.
        check_finite("grams", item.grams)
        if item.food_id in seen:
            raise CaloriesError(
                f'Food {item.food_id} "{food["name"]}" is listed twice: give it once, '
                "with the total grams"
            )
        seen.add(item.food_id)


def _check_name_free(conn: sqlite3.Connection, name_key: str, recipe_id: int | None) -> None:
    row = conn.execute(
        "SELECT id, name FROM recipes WHERE name_key = ? AND id IS NOT ?", (name_key, recipe_id)
    ).fetchone()
    if row:
        raise CaloriesError(
            f'Recipe {row["id"]} "{row["name"]}" already has this name; '
            "use update_recipe to change that recipe"
        )


def _insert_items(conn: sqlite3.Connection, recipe_id: int, items: Sequence[RecipeItem]) -> None:
    conn.executemany(
        "INSERT INTO recipe_items (recipe_id, food_id, grams) VALUES (?, ?, ?)",
        [(recipe_id, item.food_id, item.grams) for item in items],
    )


def save_recipe(
    conn: sqlite3.Connection,
    *,
    name: str,
    items: Sequence[RecipeItem],
    portions: float | None = None,
    cooked_weight_g: float | None = None,
) -> dict[str, Any]:
    """Add a recipe with its ingredients in one transaction; a taken name, an unknown or
    repeated food, or neither portions nor cooked_weight_g is an error (nothing written)."""
    name = name.strip()
    name_key = normalize_key(name)  # Blank -> CaloriesError.
    if portions is None and cooked_weight_g is None:
        raise CaloriesError(
            "Give portions (how many portions the pot makes) and/or cooked_weight_g "
            "(the weight of the cooked dish)"
        )
    _check_amounts(portions, cooked_weight_g)
    _check_items(conn, items)
    with conn:
        _check_name_free(conn, name_key, None)
        recipe_id = conn.execute(
            "INSERT INTO recipes (name, name_key, portions, cooked_weight_g) VALUES (?, ?, ?, ?)",
            (name, name_key, portions, cooked_weight_g),
        ).lastrowid
        _insert_items(conn, recipe_id, items)
    return get_recipe(conn, recipe_id)


def update_recipe(
    conn: sqlite3.Connection,
    recipe_id: int,
    *,
    name: str | None = None,
    items: Sequence[RecipeItem] | None = None,
    portions: float | None = None,
    cooked_weight_g: float | None = None,
) -> dict[str, Any]:
    """Change the given fields (None = keep); `items` replaces the whole ingredient list.
    Diary entries keep their snapshot."""
    values: dict[str, Any] = {}
    if name is not None:
        values["name"] = name.strip()
        values["name_key"] = normalize_key(name)
    if portions is not None:
        values["portions"] = portions
    if cooked_weight_g is not None:
        values["cooked_weight_g"] = cooked_weight_g
    if not values and items is None:
        raise CaloriesError("Nothing to change: give name, items, portions or cooked_weight_g")
    _check_amounts(portions, cooked_weight_g)
    recipe_row(conn, recipe_id)  # Unknown id -> CaloriesError.
    if items is not None:
        _check_items(conn, items)
    with conn:
        if name is not None:
            _check_name_free(conn, values["name_key"], recipe_id)
        if values:
            assignments = ", ".join(f"{field} = ?" for field in values)
            conn.execute(
                f"UPDATE recipes SET {assignments} WHERE id = ?", [*values.values(), recipe_id]
            )
        if items is not None:
            conn.execute("DELETE FROM recipe_items WHERE recipe_id = ?", (recipe_id,))
            _insert_items(conn, recipe_id, items)
    return get_recipe(conn, recipe_id)


def find_recipe(conn: sqlite3.Connection, query: str | None = None) -> list[dict[str, Any]]:
    """Recipes whose name has every word of `query` (as a `normalize_key()` substring), an
    exact name first; no query lists all. Ordered by name, at most `FIND_LIMIT`. No match is
    an empty list, not an error."""
    if query is None or not query.strip():
        condition, params = "1", {}
        key = None
    else:
        key = normalize_key(query)
        condition, params = words_condition("name_key", key)
    rows = conn.execute(
        f"""
        SELECT * FROM recipes WHERE {condition}
        ORDER BY name_key = :key DESC, name_key, id
        LIMIT {FIND_LIMIT}
        """,
        {"key": key, **params},
    ).fetchall()
    return [_recipe_out(conn, row) for row in rows]
