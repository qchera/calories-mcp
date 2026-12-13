# Журнал задачі A5 — Open Food Facts у `find_food`

- PR: #5
- Гілка: `feat/a5-open-food-facts`

## Очікуваний результат

- `find_food` спершу шукає в бібліотеці (як було); лише якщо там нічого немає — Open Food Facts: штрихкод → читання продукту, назва → пошук (до 10).
- Кандидати з OFF — в окремому списку `off_results`, без `id`, у базу не пишуться; у кожного назва, бренд, штрихкод, КБЖВ на 100 г (немає — `null`, не 0), `serving_g` (лише грами), `source: "off"`, `source_ref` = штрихкод. Модель зберігає вибраний через `save_food(..., source="off", source_ref=код)`.
- Значення OFF поза межами вводу (наприклад 4240 ккал на 100 г) → `null` цього нутрієнта, продукт лишається.
- Ліміти в процесі: 11-й пошук за хвилину → `CaloriesError` одразу, без очікування; після вікна — знову можна. Так само 15 читань продукту.
- Тайм-аут 10 с, мережеві помилки, 5xx (503) → `CaloriesError` «Open Food Facts is unavailable (…); try later or enter values from the label», що доходить до моделі через `mcp.Client`.
- User-Agent — рівно `calories-mcp/0.1.0`. Тести не ходять у мережу. Один живий запит за штрихкодом Axa повертає КБЖВ.

## Що зроблено

- `src/calories_mcp/off.py`: `OffClient` (`httpx2.Client`, `base_url` `https://world.openfoodfacts.org`, тайм-аут 10 с, User-Agent), `product()` (`/api/v2/product/{code}`), `search()` (`/cgi/search.pl`), `product_out()` (перетворення й межі), `RateLimiter` (deque часів, `threading.Lock`, годинник підставляється), `client()` — один клієнт на процес.
- `tools.find_food`: бібліотека → якщо порожньо, OFF; відповідь `{foods: [], off_results, note}`. `server.py`: анотація `READ_ONLY_OPEN_WORLD`, новий опис `find_food`, оновлені `INSTRUCTIONS`.
- `pyproject.toml`: `httpx2>=2.18,<3` як пряма залежність (D10), `uv.lock` оновлено.
- Тести: `tests/test_off.py` (40), фікстури `tests/fixtures/off/` (форма з живих відповідей 13.12.2026, обрізана до потрібних полів; два штрихкоди AXA справжні, решта — синтетичні `40000000000xx`); `conftest.py` — autouse-заборона вихідних IP-з'єднань і DNS (`no_network`) і OFF-клієнт за замовчуванням, що валить тест на будь-якому запиті (`off_client`).
- Рішення в межах специфікації:
  - Форма: окремий список `off_results`, а не змішування з `foods` — бібліотечні результати не змінились, а відсутність `id` і `note` показують моделі, що це не збережено.
  - Значення поза межами → `null` нутрієнта (продукт лишається): модель бачить решту значень і просить етикетку для відсутнього.
  - Пошук — легасі `cgi/search.pl`: у API v2 повнотекстового пошуку немає (документація OFF через Context7), а Search-a-licious (`search.openfoodfacts.org/search`) на живий запит 13.12.2026 відповів HTTP 500.
  - Без повтору після 503 (простіше; 503 — глобальний ліміт OFF, повтор з'їдав би наш ліміт).
  - Помилка OFF — `CaloriesError`: бібліотечних результатів вона не ховає, бо OFF викликається лише коли їх немає.
  - Штрихкод не з самих цифр → порожній список без запиту (щоб у шлях URL не потрапляло довільне введення).

## Документація

- Context7 `/pydantic/httpx2` (`MockTransport`, `Client`, винятки) — назви звірено з установленим `httpx2` 2.18.1 у `.venv` (`Client(base_url, headers, timeout, transport)`, `MockTransport`, `TimeoutException` ⊂ `TransportError` ⊂ `HTTPError`).
- Context7 `/websites/openfoodfacts_github_io_openfoodfacts-server_api` (v2 product, ліміти 15/10 на хвилину, 503 від глобальних лімітів, повнотекстовий пошук не у v2) і `/websites/openfoodfacts_github_io` (Search-a-licious `GET /search`, `cgi/search.pl`).
- Живі запити 13.12.2026 (по одному на ендпоінт, User-Agent `calories-mcp/0.1.0`): `search.pl` «axa granola» → 200, 40 результатів; `api/v2/product/4820237692566` → 200, `status: 1`; Search-a-licious → 500.

## Жива перевірка (вручну, не в тестах)

Скрипт поза репозиторієм, бере справжній `OffClient`:

```python
import json
import sys

from calories_mcp import off

barcode = sys.argv[1] if len(sys.argv) > 1 else "4820237692566"
print(json.dumps(off.OffClient().product(barcode), ensure_ascii=False, indent=2))
```

Запуск: `uv run --project <шлях до репозиторію> python off_live.py [штрихкод]`.

## Перевірка

| Очікувано | Фактично | Збіг |
| --- | --- | --- |
| Збіг у бібліотеці → OFF не викликається | `test_library_hit_does_not_call_off` (за назвою і штрихкодом, 0 запитів до заглушки) | так |
| Промах + штрихкод → продукт OFF, перетворений, у базу не записаний | `test_library_miss_by_barcode_returns_the_off_product_unsaved` (шлях `/api/v2/product/4820237692566`, 0 рядків у `foods`), `test_off_result_saves_through_save_food` | так |
| Промах + назва → пошук, до 10 | `test_library_miss_by_name_searches_off` (`/cgi/search.pl`, `search_terms`, `page_size=10`) | так |
| Немає нутрієнта → `null` | `test_missing_nutrient_is_null_not_zero`, `test_product_without_nutriments_maps_to_nulls` | так |
| 4240 ккал / 120 г жиру → `null`; порція в мл → `null` | `test_out_of_range_values_are_null`, `test_kcal_mapping` (10 випадків: рядок, bool, inf, NaN, −1, 1000,1, межі 0 і 1000) | так |
| Немає продукту → порожній список | `test_product_not_found_is_an_empty_list` (`status: 0`), `test_product_http_404_is_an_empty_list`, `test_non_digit_barcode_does_not_call_off` | так |
| 503 / тайм-аут → `CaloriesError` до моделі через `mcp.Client` | `test_503_reaches_the_model_through_the_server`, `test_timeout_reaches_the_model_through_the_server`; клієнт: `test_server_error_is_unavailable` (500/502/503), `test_network_errors_are_unavailable`, `test_unreadable_answer_is_unavailable`, `test_client_error_status_is_reported` (429) | так |
| 11-й пошук за хвилину → відмова; після вікна — дозволено | `test_11th_search_in_a_minute_is_refused_then_allowed_after_the_window` («try again in 50 s», відмова до OFF не дійшла), `test_16th_product_read_in_a_minute_is_refused`, `test_rate_limiter_window_slides`, `test_rate_limit_reaches_the_model_through_the_server` | так |
| User-Agent рівно `calories-mcp/0.1.0` | `test_user_agent_is_generic` (заголовок запиту) | так |
| Тести без мережі | `test_tests_cannot_reach_the_network`, `test_a_real_off_client_cannot_reach_the_network`, `test_default_off_client_fails_on_any_request` | так |
| Анотація `find_food` — лише читання, `open_world` | `test_server_registers_every_tool_with_its_annotations` (`READ_ONLY_OPEN_WORLD`) | так |
| `uv run pytest -q` | 300 passed (було 260) | так |
| `ruff check .`, `ruff format --check .` | чисто | так |
| stdio `tools/list` | 11 інструментів, `find_food` з `openWorldHint: true` | так |
| Живий запит за штрихкодом Axa | 4820237692566 → «Granola лісові ягоди», AXA: 424 ккал, білки 7,9, жири 11, вуглеводи 71 на 100 г, `serving_g` 100 | так |

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | `/code-review high` | Штрихкод, введений як на упаковці — групами цифр («4 820237 692566») чи з дефісами, — не знаходився в бібліотеці (точний збіг) і не йшов до OFF (`clean_text` обрізав лише краї, внутрішні пробіли не проходили `isdigit()`): власник чув «немає ні в бібліотеці, ні в OFF». Тепер `text.normalize_barcode()` прибирає пробіли й дефіси (порожнє → `None`); її використовують `library.find_food`, `save_food`, `update_food` (у базі — канонічні цифри, тож UNIQUE-перевірка «barcode taken» спрацьовує за будь-якого написання) і `OffClient.find` / `product`. Не самі цифри після нормалізації — як і раніше, без запиту. Старі рядки бази з пробілами не переписуються | `tests/test_off.py::test_barcode_typed_in_groups_reaches_off_as_digits` (3 випадки: «4 820237 692566», «4820237-692566», « 4820237 - 692566 » → запит `/api/v2/product/4820237692566`, продукт повернуто), `test_barcode_not_all_digits_after_normalization_does_not_call_off`; `tests/test_library.py::test_save_food_stores_the_barcode_as_digits_only`, `test_update_food_stores_the_barcode_as_digits_only`, `test_duplicate_barcode_in_another_spelling_is_taken`; `tests/test_text.py::test_normalize_barcode_drops_spaces_and_hyphens` (7 випадків). До виправлення 6 падали: `assert [] == ['4820237692566']` (×3, OFF не викликався), `assert '4 820237 692566' == '4820237692566'`, `assert '4820237-692566' == '4820237692566'`, `DID NOT RAISE CaloriesError`; тест «не цифри → без запиту» проходив і до | виправлено, `26aa023` |
| 2 | `/code-review medium` | 12-цифровий UPC-A з упаковки (`012345678905`) і код, який для нього повертає OFF (`0012345678905`), — різні рядки: продукт, збережений з OFF, не знаходився в бібліотеці за введеним кодом (знову йшов запит до OFF), а той самий продукт можна було зберегти вдруге під іншим написанням — UNIQUE не спрацьовував. Живий запит 13.12.2026 (User-Agent `calories-mcp/0.1.0`): `GET https://world.openfoodfacts.org/api/v2/product/009800895007?fields=code,product_name,brands` → `code` `0009800895007` (Nutella), тобто OFF доповнює UPC-A нулем до 13 цифр. Тепер `normalize_barcode()` робить так само; `off.product_out` віддає `normalize_barcode(code)` у `barcode` і `source_ref` | `tests/test_off.py::test_off_product_saved_from_its_code_is_found_by_the_typed_upc_a` (другий `find_food(barcode="012345678905")` знаходить збережений продукт, до OFF лише перший запит), `test_product_out_gives_the_canonical_barcode` (3 написання); `tests/test_library.py::test_save_food_stores_a_upc_a_as_the_13_digit_ean`, `test_duplicate_upc_a_and_ean_13_spelling_is_taken` (2 випадки, `save_food` і `update_food`); `tests/test_text.py::test_normalize_barcode_drops_spaces_and_hyphens` (+8 випадків: UPC-A у групах і з дефісами → 13 цифр; EAN-8, EAN-13, 14 цифр, 12 не-цифр і 12 не-ASCII цифр — як є). До виправлення падали: `assert '012345678905' == '0012345678905'`, `assert [] == ['0012345678905']` (test_off.py:121, продукт не знайдено в бібліотеці), `DID NOT RAISE CaloriesError` (×2) | виправлено, `02baa56` |
| 3 | `/code-review medium` | Рядки `foods.barcode`, збережені до нормалізації (раунд 1 їх не переписував), лишалися з пробілами чи дефісами або 12-цифровими — точний пошук за канонічним кодом їх не знаходив, а UNIQUE пропускав дубль у канонічному написанні. Тепер міграція `0002_canonical_barcodes.sql` переписує їх у ту саму форму (прибрати пробіл, таб, LF, CR, нерозривний пробіл, дефіс; порожнє → `NULL`; 12 цифр за `GLOB` → `'0' ||`). Два рядки, що зводяться до одного коду, валять UNIQUE: `migrate()` відкочує міграцію, база лишається на версії 1 — свідомо гучна відмова | `tests/test_db.py::test_migration_0002_rewrites_barcodes_to_the_canonical_form` (7 випадків: «4 820237 692566» → `4820237692566`, «012345678905» → `0012345678905`, EAN-8 і 12 не-цифр — як є; після міграції `find_food` за введеним кодом знаходить рядок), `test_migration_0002_with_a_duplicate_fails_and_stays_at_version_1` (`IntegrityError` UNIQUE, версія 1, дані без змін); оновлено `test_migrations_are_packaged_in_order` (`[1, 2]`) і тести, що чекали версію 1, — тепер `LATEST`. До виправлення падали: `assert [1] == [1, 2]`, `assert '4 820237 692566' == '4820237692566'` (test_db.py:151), `assert '012345678905' == '0012345678905'` (test_db.py:149), `DID NOT RAISE IntegrityError` | виправлено, `02baa56` |
| 4 | `/code-review medium`, раунд 3 | OFF переписує коди не лише для UPC-A (наприклад 14-цифровий код з нулем спереду повертає 13-цифровим), а бібліотека зберігала `code` OFF: код, який власник вводить згодом, не збігався з бібліотекою, і той самий продукт можна було зберегти двічі під двома написаннями. Тепер у кандидата OFF за штрихкодом `barcode` — запитаний код (`normalize_barcode()` введеного), `source_ref` — `code` OFF; для пошуку за назвою `barcode` = `normalize_barcode(code OFF)`. Опис `find_food` для моделі: зберігати з `barcode` і `source_ref` кандидата | `tests/test_off.py::test_off_result_keeps_the_requested_barcode_so_the_same_typing_hits_the_library` (`find_food(barcode="04820237692566")`, OFF відповідає `code` `4820237692566` → `barcode` `04820237692566`, `source_ref` `4820237692566`; після `save_food` той самий `find_food` знаходить продукт у бібліотеці, до OFF лише один запит). Тест UPC-A (раунд 2) проходить без змін. До виправлення падав: `assert '4820237692566' == '04820237692566'` (test_off.py:145) | виправлено, `bdda2c0` |

Раунд 2 — другий раунд виправлень того самого коду (штрихкоди), тож замість латки ще одного місця виклику — одна канонічна форма штрихкоду (`normalize_barcode()`, див. DESIGN «Канонічний штрихкод») скрізь: ввід, пошук, UNIQUE, відповідь OFF і вже збережені рядки (міграція 0002). Перевірка: до виправлення 15 тестів падали, після — `uv run pytest -q` 339 passed (було 316), `ruff check .` і `ruff format --check .` чисті, stdio `tools/list` — 11 інструментів.

Раунд 3 — третій раунд того самого коду (штрихкоди), тож підхід змінено: ми більше не дзеркалимо внутрішніх правил OFF щодо кодів (лишаються `normalize_barcode()` — пробіли, дефіси, доповнення UPC-A, перевірене наживо, — і міграція 0002), а зберігаємо код, який запитав власник. Залишковий випадок — той самий продукт, введений у двох написаннях, які OFF вважає одним (14 цифр з нулем спереду і 13 цифр), може дати два рядки — рідкісний, прийнятий і описаний у DESIGN «Канонічний штрихкод»; подальших раундів рев'ю цього коду не буде. Перевірка: до виправлення 1 тест падав, після — `uv run pytest -q` 340 passed (було 339), `ruff check .` і `ruff format --check .` чисті.
