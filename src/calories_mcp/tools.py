"""The MCP tool functions: thin wrappers that parse arguments and call `library` /
`recipes` / `diary` (and `off`, Open Food Facts, and `usda`, USDA FoodData Central, from
`find_food` when the library has no match).

Each call opens its own short-lived connection: sync tools run on worker threads, and a
sqlite3 connection must not be shared between threads. The schema is migrated once, when the
server is built (`server.build_server`). Argument names, types and `Field` descriptions become
the tool's input schema; docstrings are not used as descriptions (see `server.TOOLS`).
"""

import sqlite3
from contextlib import closing
from typing import Annotated, Any

from pydantic import Field

from calories_mcp import db, diary, library, off, recipes, usda
from calories_mcp.dates import parse_date
from calories_mcp.diary import LogItem
from calories_mcp.errors import CaloriesError
from calories_mcp.library import (
    COOKED_WEIGHT_G,
    GRAMS,
    KCAL,
    MACRO_G,
    PORTIONS,
    RECIPE_PORTIONS,
    SERVING_G,
    Source,
)
from calories_mcp.recipes import RecipeItem

Kcal = Annotated[
    float | None,
    Field(**KCAL.field_kwargs(), description="Per 100 g; null if unknown (never guess 0)"),
]
MacroG = Annotated[
    float | None,
    Field(**MACRO_G.field_kwargs(), description="Per 100 g; null if unknown (never guess 0)"),
]
# update_food: null means "keep the current value", not "unknown".
NewKcal = Annotated[float | None, Field(**KCAL.field_kwargs(), description="Per 100 g")]
NewMacroG = Annotated[float | None, Field(**MACRO_G.field_kwargs(), description="Per 100 g")]
ServingG = Annotated[
    float | None, Field(**SERVING_G.field_kwargs(), description="One serving in grams")
]
Portions = Annotated[
    float | None,
    Field(**RECIPE_PORTIONS.field_kwargs(), description="How many portions the whole pot makes"),
]
CookedWeight = Annotated[
    float | None,
    Field(**COOKED_WEIGHT_G.field_kwargs(), description="Weight of the whole cooked dish in grams"),
]
# One short line each: the full rule is in find_food's description (server.TOOLS).
FOUND = "off_results/usda_results are candidates, NOT saved; see find_food's description."
NOT_FOUND = "Not in the library or the outside sources: ask the owner for the label values."
DateArg = Annotated[
    str | None, Field(description='YYYY-MM-DD, "today" or "yesterday" (Kyiv); default today')
]


def _connection() -> closing[sqlite3.Connection]:
    return closing(db.connect())


def _day(value: str | None):
    return None if value is None else parse_date(value)


def save_food(
    name: str,
    kcal: Kcal,
    protein: MacroG,
    fat: MacroG,
    carbs: MacroG,
    source: Annotated[
        Source,
        Field(description="off = Open Food Facts, usda, label = from the label, estimate"),
    ],
    brand: str | None = None,
    barcode: str | None = None,
    serving_g: ServingG = None,
    source_ref: Annotated[str | None, Field(description="OFF code or USDA FDC id")] = None,
    verified: Annotated[bool, Field(description="The owner checked it against the label")] = False,
    aliases: Annotated[
        list[str] | None, Field(description="What the owner calls it, e.g. гранола")
    ] = None,
) -> dict[str, Any]:
    with _connection() as conn:
        return library.save_food(
            conn,
            name=name,
            kcal=kcal,
            protein=protein,
            fat=fat,
            carbs=carbs,
            source=source,
            brand=brand,
            barcode=barcode,
            serving_g=serving_g,
            source_ref=source_ref,
            verified=verified,
            aliases=aliases or (),
        )


def update_food(
    food_id: int,
    name: str | None = None,
    brand: str | None = None,
    barcode: str | None = None,
    kcal: NewKcal = None,
    protein: NewMacroG = None,
    fat: NewMacroG = None,
    carbs: NewMacroG = None,
    serving_g: ServingG = None,
    source: Source | None = None,
    source_ref: str | None = None,
    verified: bool | None = None,
    add_aliases: list[str] | None = None,
    remove_aliases: list[str] | None = None,
) -> dict[str, Any]:
    changes = {
        "name": name,
        "brand": brand,
        "barcode": barcode,
        "kcal": kcal,
        "protein": protein,
        "fat": fat,
        "carbs": carbs,
        "serving_g": serving_g,
        "source": source,
        "source_ref": source_ref,
        "verified": verified,
    }
    with _connection() as conn:
        return library.update_food(conn, food_id, changes, add_aliases or (), remove_aliases or ())


def find_food(
    query: Annotated[str | None, Field(description="Food name, brand or alias")] = None,
    barcode: str | None = None,
) -> dict[str, Any]:
    with _connection() as conn:
        foods = library.find_food(conn, query=query, barcode=barcode)
    if foods:
        return {"foods": foods}
    # Library first (D2): the outside sources only when nothing is saved. Open Food Facts by
    # the library's rule; USDA by name only, and only with a key (D11).
    by_name = query is not None and bool(query.strip())
    result: dict[str, Any] = {"foods": []}
    notes: list[str] = []
    errors: list[CaloriesError] = []
    try:
        result["off_results"] = off.CLIENT.find(query, barcode)
    except CaloriesError as error:
        if not (by_name and usda.CLIENT.configured):
            raise  # The only source asked: its error is the answer, as before USDA.
        result["off_results"] = []
        errors.append(error)
    if by_name and not usda.CLIENT.configured:
        notes.append(usda.NOT_CONFIGURED)
    elif by_name:
        try:
            result["usda_results"] = usda.CLIENT.search(query)
        except CaloriesError as error:
            if errors:  # Both sources failed: nothing to show.
                raise CaloriesError(f"{errors[0]}. {error}") from None
            result["usda_results"] = []
            errors.append(error)
    found = result["off_results"] or result.get("usda_results")
    notes.insert(0, FOUND if found else NOT_FOUND)
    notes.extend(f"{error} (the other source's results are shown)." for error in errors)
    result["note"] = " ".join(notes)
    return result


def save_recipe(
    name: str,
    items: Annotated[list[RecipeItem], Field(min_length=1)],
    portions: Portions = None,
    cooked_weight_g: CookedWeight = None,
) -> dict[str, Any]:
    with _connection() as conn:
        return recipes.save_recipe(
            conn, name=name, items=items, portions=portions, cooked_weight_g=cooked_weight_g
        )


def update_recipe(
    recipe_id: int,
    name: str | None = None,
    items: Annotated[
        list[RecipeItem] | None,
        Field(min_length=1, description="Replaces the whole ingredient list"),
    ] = None,
    portions: Portions = None,
    cooked_weight_g: CookedWeight = None,
) -> dict[str, Any]:
    with _connection() as conn:
        return recipes.update_recipe(
            conn,
            recipe_id,
            name=name,
            items=items,
            portions=portions,
            cooked_weight_g=cooked_weight_g,
        )


def find_recipe(
    query: Annotated[str | None, Field(description="Recipe name words; omit to list all")] = None,
) -> dict[str, Any]:
    with _connection() as conn:
        return {"recipes": recipes.find_recipe(conn, query)}


def log(
    items: Annotated[list[LogItem], Field(min_length=1)],
    date: DateArg = None,
) -> dict[str, Any]:
    day = _day(date)
    with _connection() as conn:
        return diary.log(conn, items, day)


def edit_entry(
    entry_id: int,
    grams: Annotated[
        float | None, Field(**GRAMS.field_kwargs(), description="New eaten grams")
    ] = None,
    portions: Annotated[
        float | None,
        Field(
            **PORTIONS.field_kwargs(),
            description="New eaten portions (recipe entries in portions)",
        ),
    ] = None,
    date: Annotated[
        str | None, Field(description='Move to this day: YYYY-MM-DD, "today" or "yesterday"')
    ] = None,
) -> dict[str, Any]:
    day = _day(date)
    with _connection() as conn:
        return diary.edit_entry(conn, entry_id, grams=grams, day=day, portions=portions)


def delete_entry(entry_id: int) -> dict[str, Any]:
    with _connection() as conn:
        return diary.delete_entry(conn, entry_id)


def get_day(date: DateArg = None) -> dict[str, Any]:
    day = parse_date(date or "today")
    with _connection() as conn:
        return diary.get_day(conn, day)


def get_week(
    end_date: Annotated[
        str | None,
        Field(description='Last day: YYYY-MM-DD, "today" or "yesterday" (Kyiv); default today'),
    ] = None,
) -> dict[str, Any]:
    day = parse_date(end_date or "today")
    with _connection() as conn:
        return diary.get_week(conn, day)
