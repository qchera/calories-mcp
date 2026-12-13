# Журнал задачі A4 — рецепти

- PR: #4
- Гілка: `feat/a4-recipes`

## Очікуваний результат

- `save_recipe` / `update_recipe` / `find_recipe`; `log` приймає рецепт порціями або грамами готової страви; `edit_entry` — нові порції для запису порціями.
- «½ капеліні з фаршем» (500 г капеліні 359/12,5/2/71 + 400 г фаршу 143/17,4/8,1/0, 2 порції) → запис = КБЖВ каструлі / 4, без мережі; 300 г тієї ж страви при `cooked_weight_g` = 1350 → КБЖВ каструлі × 300 / 1350.
- Нутрієнт, невідомий в одному інгредієнті, — `null` у рецепті й у записі, `incomplete` у `get_day` його рахує.
- Помилки: немає ні `portions`, ні `cooked_weight_g`; невідомий продукт (нічого не записано); продукт двічі; зайнята назва («Борщ» / «борщ»); порції для рецепта лише з вагою; `servings` для рецепта; і `food_id`, і `recipe_id`; порції для запису в грамах.
- `update_recipe` не змінює знімки минулих записів; `items` замінює список повністю.

## Що зроблено

- `src/calories_mcp/recipes.py`: `RecipeItem`, `save_recipe`, `update_recipe`, `find_recipe`, `get_recipe`, `recipe_totals`. КБЖВ рецепта не зберігається, а рахується з продуктів під час читання.
- `diary.py`: `LogItem` з `recipe_id` і `portions`; `edit_entry(portions=…)`. `tools.py` / `server.py`: 3 нові інструменти (усього 11), оновлені описи `log`, `edit_entry`, `get_day` і `INSTRUCTIONS`.
- Спільне з `library.py`: `words_condition()` (пошук за словами — тепер і для `find_food`, і для `find_recipe`) і `scale()` (переїхав із `diary.py`).
- Міграції не додано: `0001_init.sql` уже має `recipes`, `recipe_items` і `entries.portions` з потрібними `CHECK`.
- Рішення в межах специфікації: повтор продукту в `items` — помилка (не сума); `per_portion` / `per_100g` — `null`, якщо в рецепта немає `portions` / `cooked_weight_g`; `update_recipe` не вміє прибрати `portions` чи `cooked_weight_g` (`null` = «не міняти»), тож хоча б одне лишається завжди.

## Перевірка

| Очікувано | Фактично | Збіг |
| --- | --- | --- |
| ½ порції «Капеліні з фаршем» = каструля / 4 без мережі | `tests/test_recipes.py::test_half_capellini_with_mince_is_computed_from_the_recipe` (сокети заборонено): у базі 591,75 ккал, 33,025 / 10,6 / 88,75; на виході 591,8 / 33,0 / 10,6 / 88,8 | так |
| 300 г при 1350 г = каструля × 300 / 1350 | `test_grams_of_the_cooked_dish_scale_by_cooked_weight`: 526,0 ккал | так |
| Невідомий жир в інгредієнті → `null` у рецепті, записі, `incomplete` = 1 | `test_unknown_nutrient_in_an_ingredient_is_unknown_for_the_dish` | так |
| Помилки перевірки (8 випадків зі специфікації) | тести `test_recipe_needs_portions_or_cooked_weight`, `test_unknown_food_writes_nothing`, `test_same_food_twice_is_an_error`, `test_taken_name_folds_case_and_cyrillic`, `test_portions_on_a_weight_only_recipe_is_an_error`, `test_log_item_validation`, `test_edit_grams_on_a_portions_entry_and_portions_on_a_grams_entry_are_errors` | так |
| `update_recipe` не міняє минулі записи; `items` замінює список | `test_update_cooked_weight_keeps_past_entries`, `test_update_items_replaces_the_ingredient_list` | так |
| Через `mcp.Client`: нові інструменти з правильними анотаціями, `CaloriesError` доходить до моделі | `tests/test_server.py`: `test_server_registers_every_tool_with_its_annotations`, `test_recipe_save_find_log_update_end_to_end`, `test_recipe_errors_reach_the_model`, `test_duplicate_recipe_name_reaches_the_model` | так |
| `uv run pytest -q` | 180 passed (було 139) | так |
| `ruff check .`, `ruff format --check .` | чисто | так |
| stdio `tools/list` | 11 інструментів: find_food, save_food, update_food, find_recipe, save_recipe, update_recipe, log, edit_entry, delete_entry, get_day, get_week | так |

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | `/code-review high` | Порції на виході округлювались до 0,1: ¼ порції показувалась як 0,2 (`round(0.25, 1) == 0.2`), 0,75 — як 0,8, рецепт на 2,25 порції — як 2,2. Тепер порції рецептів і записів — до 0,01, грами й нутрієнти — до 0,1; `DESIGN.md` оновлено | `tests/test_recipes.py::test_quarter_portions_are_shown_to_two_decimals` (0,25 / 0,75 / 1,25: `log`, `get_day`, `edit_entry`), `test_recipe_portions_are_shown_to_two_decimals` (2,25: `save_recipe`, `find_recipe`); до виправлення: `assert 0.2 == 0.25`, `0.8 == 0.75`, `1.2 == 1.25`, `2.2 == 2.25` | виправлено, `6a55dcd` (+ docstring `a6e5922`) |
| 2 | `/code-review high` | `Field(gt=0)` пропускає inf, а lax-режим перетворює рядок `"Infinity"` на inf: `save_recipe(portions=inf)` давав 0 ккал на порцію; `log` / `edit_entry` з inf записували kcal = inf (проходить `CHECK kcal >= 0`), підсумки `get_day` ставали `Infinity` (не валідний JSON). Тепер `allow_inf_nan=False` на всіх float-аргументах інструментів (`save_food` / `update_food` КБЖВ і `serving_g`, `save_recipe` / `update_recipe` `portions` / `cooked_weight_g`, `edit_entry` `grams` / `portions`) і в `LogItem` / `RecipeItem`; логіка (`_check_values`, `_check_amounts`, `_check_items`, `log`, `edit_entry`) кидає `CaloriesError` «… must be a finite number» для прямих викликів. Побічно знайдено: NaN у SQLite зберігався як NULL і падав сирим `IntegrityError` | `tests/test_server.py::test_infinite_or_nan_amounts_are_a_tool_error_and_write_nothing` (16 випадків через `mcp.Client`, 13 з inf падали до виправлення: `is_error=False`, `"kcal": Infinity`; 3 з NaN уже відхилялись `gt=0` — лишились як захист); логіка: `test_library.py::test_non_finite_values_are_rejected_and_write_nothing`, `test_recipes.py::test_save_and_update_recipe_reject_non_finite_amounts`, `test_recipe_rejects_non_finite_ingredient_grams`, `test_log_rejects_non_finite_recipe_amounts`, `test_edit_entry_rejects_non_finite_portions`, `test_diary.py::test_log_rejects_non_finite_food_amounts`, `test_edit_entry_rejects_non_finite_grams` (17 випадків, усі падали до виправлення: `DID NOT RAISE` або `IntegrityError`) | виправлено, `a4ea881` |
| 3 | `/code-review medium` (раунд 2) | Скінченні, але крайні значення все одно переповнювались до inf: рецепт 500 г пасти, `cooked_weight_g` = 1350, `log` `grams` = 1e308 → запис 1,33e308 ккал, двічі → сума `get_day` `Infinity` (не валідний JSON); `save_recipe(portions=1e-308)` → `per_portion` = inf у `find_recipe`, а 1 порція записувала inf-знімок (проходить `CHECK kcal >= 0`); `save_food(kcal=1e308)` так само. Це другий раунд виправлень того самого коду «нескінченних чисел», тож підхід змінено: замість ще однієї перевірки скінченності на виході — реалістичні межі на кожен вхід (`Range` і константи в `library.py`, ті самі в `Field` інструментів / `LogItem` / `RecipeItem` і в перевірках логіки; `check_finite` прибрано — inf/NaN поза будь-якою межею). Межі — у `DESIGN.md`, «Межі вводу». Лише вхід: старі рядки бази не перевіряються | `tests/test_server.py::test_out_of_range_amounts_are_a_tool_error_and_write_nothing` (18 випадків через `mcp.Client`, зокрема 1e308 г продукту й рецепта, `portions` = 1e-308, `kcal` = 1e308), `test_range_bounds_show_in_the_tool_schemas`, `test_boundary_amounts_are_accepted`; логіка: `test_library.py::test_out_of_range_values_are_rejected_and_write_nothing`, `test_boundary_values_are_accepted`, `test_bounds_are_input_only_an_older_row_stays_usable`, `test_recipes.py::test_save_and_update_recipe_reject_out_of_range_amounts`, `test_recipe_rejects_out_of_range_ingredient_grams`, `test_log_rejects_out_of_range_recipe_amounts`, `test_recipe_boundary_amounts_are_accepted`, `test_diary.py::test_log_rejects_out_of_range_food_amounts`, `test_edit_entry_rejects_out_of_range_grams`, `test_boundary_food_amounts_are_accepted`. До виправлення 36 з нових тестів падали (`is_error=False` з `"kcal": Infinity`, `DID NOT RAISE`, у схемі немає `maximum`); граничні значення проходили й до, і після. Тести з повідомленнями «must be a finite number» / «can't be negative» / «greater than 0» переведено на нові повідомлення; тестовий продукт на 999 ккал у `test_edit_grams_rescales_the_snapshot` → 800 | виправлено, `a09be61` |
