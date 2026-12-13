# Закриті задачі беклогу

Задачі з [`../BACKLOG.md`](../BACKLOG.md), які зроблено або скасовано: той самий ID, дата і що саме зроблено. Задача переїжджає сюди в тому самому коміті, що й код, який її закриває; текст не скорочується.

---

## A. MCP-сервер (локально, stdio)

- [x] **A1. Каркас за зразком garmin-mcp** · `M` · зроблено 13.12.2026
      `pyproject.toml` (uv, Python 3.12), ruff, pytest, точка входу `calories-mcp` — лише stdio. Режим `--http` і `calories-mcp-token` — у B1. Версії MCP SDK і бібліотек перевірити через Context7. **Готово, коли:** `uv run pytest` і `uv run ruff check .` зелені, сервер стартує по stdio й видає порожній список інструментів.
      Зроблено: `pyproject.toml` (mcp 2.3.0, лише ця залежність), `server.py` з `_register`, анотаціями `READ_ONLY` / `WRITES_LOCAL_DB` і перетворенням `CaloriesError` на `ToolError`; 7 тестів. Перевірено: pytest — 7 passed, `ruff check` і `ruff format --check` чисті, stdio `tools/list` → `[]`.
      Після `/simplify` (13.12.2026): `CaloriesError` тепер підклас `ToolError`, обгортку `_tool_errors` прибрано (вона ламала `async def` інструменти — повідомлення губилось, відтворено на старому коді); `ToolSpec`/`_register` замінено на `add_tool(server, fn, *, annotations=READ_ONLY, **kwargs)`; сервер будується в `main()`, а не при імпорті. Тестів — 9, включно з асинхронним інструментом.
      Після `/code-review high` (13.12.2026): `annotations` у `add_tool` — обов'язковий параметр без значення за замовчуванням, щоб інструмент, який пише чи видаляє, не оголосився «лише читання» через пропуск. Тестів — 10. Журнал рев'ю — `feat-a1-scaffold.md`.
- [x] **A2. База SQLite і міграції** · `M` · зроблено 13.12.2026
      Таблиці з [`DESIGN.md`](../DESIGN.md#дані-sqlite), шлях до файлу — зі змінної середовища, з типовим значенням поза репозиторієм. Дата «сьогодні» — за `Europe/Kyiv`. **Готово, коли:** тести створюють базу з нуля й проганяють міграції; тест на 00:30 за Києвом дає київську дату, а не UTC.
      Зроблено: `db.py` (`CALORIES_MCP_DB`, WAL, foreign keys, міграції через `PRAGMA user_version`), `migrations/0001_init.sql` (STRICT-таблиці foods, food_aliases, recipes, recipe_items, entries з перевірками), `dates.py` (Europe/Kyiv), `errors.py`. Псевдоніми зберігаються в нижньому регістрі через Python, бо `lower()` у SQLite не знає кирилиці. Перевірено: pytest — 46 passed, ruff чистий, міграції є у зібраному wheel.
- [x] **A3. Бібліотека продуктів і запис їжі** · `L` · зроблено 13.12.2026
      `save_food`, `update_food`, `find_food` (лише бібліотека), `log`, `edit_entry`, `delete_entry`, `get_day`, `get_week`. Розрахунок КБЖВ з грамів, знімок КБЖВ у записі. **Готово, коли:** записи «100 г гранола + 200 г йогурт» дають КБЖВ з точністю ±1 до розрахунку на 100 г; зміна продукту не міняє минулі записи; сума дня = сума позицій.
      Зроблено: 8 інструментів (`find_food` лише по бібліотеці, `save_food`, `update_food`, `log`, `edit_entry`, `delete_entry`, `get_day`, `get_week`), логіка в `library.py` / `diary.py`. Перевірено: 139 тестів, рев'ю high (2 зауваження виправлено) і medium (чисто). Журнал — `feat-a3-food-library.md`, PR #3.
- [x] **A4. Рецепти** · `M` · зроблено 13.12.2026
      `save_recipe`, запис порцією або грамами готової страви. **Готово, коли:** «½ капеліні з фаршем» рахується з рецепта без зовнішніх запитів (перевіряється тестом без мережі).
      Зроблено: 3 нові інструменти (`save_recipe`, `update_recipe`, `find_recipe`), логіка в `recipes.py`; `log` приймає `{recipe_id, portions}` або `{recipe_id, grams}` готової страви, `edit_entry` — `portions`. Невідомий нутрієнт в інгредієнті — `null` для всієї страви. Без нової міграції: схема `0001` уже це вміщає. Перевірено: 180 тестів (було 139), серед них `test_half_capellini_with_mince_is_computed_from_the_recipe` із забороною сокетів; stdio — 11 інструментів. Журнал — `feat-a4-recipes.md`.
