# Журнал задачі A6 — USDA FoodData Central у `find_food`

- PR: #6
- Гілка: `feat/a6-usda-fdc`

## Очікуваний результат

- `find_food` спершу шукає в бібліотеці (як було). На промаху з `query` питає і Open Food Facts (як було), і USDA FoodData Central за назвою; кандидати — в окремих списках `off_results` і `usda_results`, без `id`, у базу не пишуться. У кандидата USDA: назва, `per_100g` (немає — `null`, не 0), `barcode` і `serving_g` — `null`, `source: "usda"`, `source_ref` = FDC id текстом.
- Типи даних — Foundation, SR Legacy, Survey (FNDDS); брендові — лише через OFF; за штрихкодом USDA не питаємо.
- Ккал — 1008; для Foundation без нього — 2048, потім 2047. Значення поза межами вводу або в іншій одиниці → `null`.
- Ключ — `USDA_FDC_API_KEY` (D11). Без ключа USDA не викликається, `note` про це каже; `DEMO_KEY` сервер не підставляє. Ключ ніколи не з'являється в URL, журналі чи повідомленні про помилку.
- Збій одного джерела не ховає результатів іншого (помилка — у `note`); збій обох — `CaloriesError`. Ліміт — 1000 запитів на годину, понад ліміт — відмова без запиту.
- Тести без мережі; один живий запит «rice cooked» з `DEMO_KEY` повертає КБЖВ на 100 г.

## Що зроблено

- `src/calories_mcp/usda.py`: `UsdaClient` (`httpx2.Client`, `base_url` `https://api.nal.usda.gov`, тайм-аут 10 с, User-Agent, ключ у `X-Api-Key`), `search()` (`/fdc/v1/foods/search`), `food_out()` (перетворення й межі), `client_from_env()` і `CLIENT` — один клієнт на процес.
- `src/calories_mcp/external.py`: спільне з OFF — `USER_AGENT`, `TIMEOUT_S`, `RateLimiter` (тепер з `service` і вікном `minute` / `hour`), `number()`, `text()`; `off.py` бере їх звідти замість власних копій.
- `tools.find_food`: OFF і USDA на промаху бібліотеки; `note` складається з коротких рядків (`FOUND` / `NOT_FOUND`, «USDA не налаштовано», помилка джерела). `server.py`: новий опис `find_food`, `INSTRUCTIONS` згадують порядок джерел.
- Тести: `tests/test_usda.py` (37), фікстури `tests/fixtures/usda/`; `conftest.py` — USDA-клієнт без ключа на транспорті, що валить тест (`failing_usda_client`, змінну `USDA_FDC_API_KEY` прибрано); `helpers.py` — `UsdaStub`, `usda_client`, `install_usda`.
- Рішення в межах специфікації:
  - Ключ — у заголовку `X-Api-Key`, а не в параметрі `api_key`, як пропонувало ТЗ: `httpx2` пише кожен URL запиту в журнал на INFO (`HTTP Request: GET <url>`), а `MCPServer` налаштовує кореневий журнал на INFO у stderr — ключ у URL опинився б у журналі Claude Desktop. api.data.gov приймає обидва способи (Developer Manual). Тож «чистити» URL у помилках не треба: його там немає, і жодне повідомлення не цитує ні запиту, ні тексту винятку; тест перевіряє це з `TESTKEY123` у тексті винятків.
  - USDA питається разом з OFF, а не лише коли OFF порожній: на «rice cooked» відповідь USDA краща, навіть коли OFF має брендові збіги.
  - Без ключа і за помилки OFF — помилка OFF, як до A6 (інших результатів немає); `note` «USDA не налаштовано» — лише коли є `query`.
  - Survey (FNDDS) додано до Foundation і SR Legacy: на «rice cooked» 8 з 10 живих результатів — саме з нього (готові страви, «Rice, white, cooked, as ingredient»).
  - `fdcId` `true` (bool — підклас int у Python) → `source_ref` `null`; знайдено тестом `test_food_out_tolerates_odd_shapes`.

## Документація

- Context7: `/websites/usda-fdc_readthedocs_io_en_v0_1_1` — сторонній Python-клієнт FDC, лише загальна форма (`dataType` як список, `pageSize`); офіційного API там немає, тож далі — офіційні сторінки через Tavily.
- https://fdc.nal.usda.gov/api-guide — ендпоінти, ліміт 1000 запитів/год (перевищення блокує ключ на годину, 429), `DEMO_KEY` 30/год і 50/добу.
- https://fdc.nal.usda.gov/api-spec/fdc_api.yaml — `GET /v1/foods/search`: `query`, `dataType` (масив, `explode: false`, `style: form` — через кому), `pageSize`; `SearchResultFood` (`fdcId`, `description`, `dataType`, `brandOwner`, `foodNutrients`).
- https://api.data.gov/docs/developer-manual/ — ключ у заголовку `X-Api-Key` або параметрі `api_key`; 403 `API_KEY_MISSING` / `API_KEY_INVALID`.
- https://fdc.nal.usda.gov/Foundation_Foods_Documentation — енергія Foundation: 2047 (Atwater General), 2048 (Atwater Specific), 1008 з жовтня 2020 у Foundation не показується.
- `httpx2` 2.18.1 у `.venv`: `Client._send_single_request` пише `logger.info('HTTP Request: %s %s ...', request.method, request.url, ...)`; `MCPServer` викликає `configure_logging("INFO")`.

## Жива перевірка (вручну, не в тестах)

Скрипт поза репозиторієм, бере справжній `UsdaClient` з публічним `DEMO_KEY` (не ключ власника) і зберігає сиру відповідь поряд — з неї взято форму фікстур:

```python
import json
import sys
from pathlib import Path

import httpx2

from calories_mcp import usda

RAW = Path(__file__).with_name("usda_raw.json")


class Recording(httpx2.HTTPTransport):
    def handle_request(self, request):
        response = super().handle_request(request)
        response.read()
        RAW.write_bytes(response.content)
        return response


query = sys.argv[1] if len(sys.argv) > 1 else "rice cooked"
client = usda.UsdaClient("DEMO_KEY", transport=Recording())
print(json.dumps(client.search(query), ensure_ascii=False, indent=2))
```

Запуск: `uv run --project <шлях до репозиторію> python usda_live.py ["rice cooked"]`.

## Перевірка

| Очікувано | Фактично | Збіг |
| --- | --- | --- |
| «rice cooked» → КБЖВ на 100 г | `test_rice_cooked_returns_per_100g_nutrients` (130 / 2,5 / 0,4 / 29, у базу не записано) | так |
| Збіг у бібліотеці → ні OFF, ні USDA | `test_library_hit_calls_neither_source` (0 запитів до обох заглушок) | так |
| Промах з `query` → обидва списки | `test_library_miss_asks_both_sources` (3 + 6, по одному запиту) | так |
| Без ключа → USDA не викликається, `note` каже | `test_without_a_key_usda_is_skipped_and_the_note_says_so` (заглушка conftest валила б тест), `test_search_without_a_key_is_refused_without_a_request`, `test_client_from_env` (порожній і з пробілів — не налаштовано) | так |
| Лише штрихкод → USDA не питається | `test_barcode_only_does_not_ask_usda` | так |
| Перетворення: 1008; 2048 перед 2047; kJ — не ккал; немає → `null`; поза межами → `null` | `test_search_maps_every_result` (6 продуктів), `test_food_out_tolerates_odd_shapes` (3 випадки) | так |
| Ключ у заголовку, не в URL; User-Agent загальний; `dataType`, `pageSize` | `test_request_sends_the_key_in_a_header_never_in_the_url` | так |
| Ключа немає в журналі | `test_request_log_lines_do_not_hold_the_key` (рядок `httpx2` з URL є, `TESTKEY123` — ні) | так |
| 5xx / тайм-аут / мережа / не JSON / 403 / 429 / 400 → `CaloriesError` без ключа | `test_errors_never_show_the_key` (10 випадків; у текстах винятків `TESTKEY123`) | так |
| Один впав — результати іншого й помилка в `note` | `test_off_failing_still_shows_usda`, `test_usda_failing_still_shows_off`, `test_rate_limit_refusal_still_shows_off` | так |
| Обидва впали → `CaloriesError` з обома причинами, до моделі через `mcp.Client` | `test_both_failing_is_an_error_naming_both`, `test_both_failing_reaches_the_model_through_the_server` | так |
| 1001-й запит за годину → відмова без запиту; через годину — можна | `test_request_over_the_hourly_limit_is_refused_then_allowed_after_the_hour` («try again in 3600 s») | так |
| Кандидат USDA зберігається через `save_food` і далі знаходиться в бібліотеці | `test_usda_result_saves_through_save_food` | так |
| Тести без мережі | `test_a_real_usda_client_cannot_reach_the_network`, `test_default_usda_client_is_not_configured_and_fails_on_any_request` | так |
| Тести OFF без змін поведінки | `tests/test_off.py` — 51 passed (лише імпорт `RateLimiter` з `external`) | так |
| `uv run pytest -q` | 377 passed (було 340) | так |
| `ruff check .`, `ruff format --check .` | чисто | так |
| stdio `tools/list` | 11 інструментів, `find_food` з `openWorldHint: true` | так |
| Живий запит «rice cooked» з `DEMO_KEY` | HTTP 200, 10 результатів (8 Survey (FNDDS), 2 SR Legacy), усі з 1008 у `KCAL`; серед них «Rice, white, cooked, as ingredient» (FDC 2710788): 130 ккал, білки 2,5, жири 0,4, вуглеводи 29 на 100 г; «Rice, cooked, NFS» (2708402): 129 / 2,7 / 0,3 / 28 | так |

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | `/code-review high` | `usda._value`: зупинявся на першому id енергії в `KCAL` (1008, 2048, 2047) і повертав `number(...)` навіть коли той давав `None` (немає `value`, не число, поза межами) — до 2048/2047 не доходив, ккал ставали `null` | `test_unusable_energy_falls_back_to_the_next_id` (1008 без `value` / `null` / "n/a" / 5000 + 2048 = 58,2): до виправлення 4 failed — `E assert None == 58.2` | виправлено, 4 passed, `2d75989` |
| 2 | `/code-review high` | `client_from_env()` виконується при імпорті; ключ не ASCII (типографські лапки, кирилиця) → `httpx2` кидає `UnicodeEncodeError` на заголовку `X-Api-Key`, і сервер не імпортується зовсім | `test_client_from_env` (+`cyrillic`, `smart-quotes`, `control` → `None`), `test_unusable_key_at_import_still_serves_tools_and_says_why` (`importlib.reload(usda)` з таким ключем → `CLIENT` = `None`, `build_server()` перелічує `find_food`, `note` = `usda.UNUSABLE_KEY` без ключа), `test_no_key_note_is_the_not_configured_one`: до виправлення 6 failed — `E UnicodeEncodeError: 'ascii' codec can't encode characters in position 0-3: ordinal not in range(128) (header 'X-Api-Key')`, `E assert <calories_mcp.usda.UsdaClient object ...> is None` (керівний символ), `E AttributeError: module 'calories_mcp.usda' has no attribute 'missing_note'`; stdio-перевірка з `USDA_FDC_API_KEY=ключ`: `tools/list: null`, exit 1 | виправлено, 6 passed; stdio з тим самим ключем — 11 інструментів, exit 0; `5a8c992` |

Після рев'ю: `uv run pytest -q` — 389 passed (було 379), `ruff check .` і `ruff format --check .` чисті, stdio `tools/list` — 11 інструментів.
