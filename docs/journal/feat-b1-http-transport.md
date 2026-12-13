# Журнал задачі B1 — HTTP-транспорт і bearer-токен

- PR: —
- Гілка: `feat/b1-http-transport`

## Очікуваний результат

- `calories-mcp --http` — Streamable HTTP на `/mcp` за адресою `CALORIES_MCP_HOST:CALORIES_MCP_PORT` (типово `127.0.0.1:8000`, D12), `stateless_http=True`, `json_response=True`, захист від DNS rebinding вимкнено.
- Кожен запит, крім `GET /health`, потребує `Authorization: Bearer <CALORIES_MCP_TOKEN>` (сталочасове порівняння); інакше 401 — і без заголовка, і з чужим токеном, і з іншою схемою; websocket без токена закривається.
- `GET /health` → 200 без токена й без даних.
- Без токена або з коротшим за 32 символи — сервер не стартує, повідомлення називає `CALORIES_MCP_TOKEN` і не містить значення, код виходу ненульовий.
- Токен береться без пробілів по краях; токен, де після цього є щось поза `!`..`~` (не друкований ASCII або пробіл), — сервер не стартує, код виходу 2, повідомлення без значення (рев'ю, раунд 1).
- Журнали — лише stderr, без токена й заголовка `Authorization`.
- `calories-mcp-token` друкує новий токен (≥32 символи) і більше нічого.
- `calories-mcp` без аргументів працює по stdio, як раніше. Нових залежностей і змінних середовища немає.

## Що зроблено

- `src/calories_mcp/remote.py`: `load_token()`, `bind_address()`, `ConfigError`, ASGI-обгортка `BearerAuth`, `health`, `build_app(token)`, `_serve` (uvicorn з `log_config=None`), `run()`, `token_main()`. Підхід перенесено з `garmin-mcp/src/garmin_mcp/remote.py`, код garmin-mcp не імпортується (D3).
- `src/calories_mcp/server.py`: `main(argv)` з `argparse` і прапорцем `--http`; `remote` імпортується лише в HTTP-режимі.
- `pyproject.toml`: точка входу `calories-mcp-token = "calories_mcp.remote:token_main"`. Залежностей не додано: uvicorn 0.56.0 і starlette 1.10.0 приходять від `mcp` (`uv.lock`), `starlette.testclient` працює на `httpx2`, що вже є.
- Тести: `tests/test_remote.py` (48).

## Документація

- Context7 `/modelcontextprotocol/python-sdk`, версія 2.3.0: `docs/run/index.md` (`stateless_http`, `json_response`, `streamable_http_path`), `docs/run/deploy.md` (типовий захист DNS rebinding — лише localhost, інакше 421; за проксі — `TransportSecuritySettings(enable_dns_rebinding_protection=False)`), `docs/run/asgi.md` (`custom_route` не автентифікується, `streamable_http_app()` підхоплює кастомні маршрути).
- Код у `.venv`: `mcp/server/mcpserver/server.py` — сигнатури `streamable_http_app(*, streamable_http_path, json_response, stateless_http, ..., transport_security, host)` і `custom_route(path, methods, ...)`; `mcp/server/transport_security.py` — поле `enable_dns_rebinding_protection`; `uvicorn/config.py` — `log_config=None` пропускає `dictConfig`; `starlette/testclient.py` — бере `httpx2`.

## Перевірки

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| POST `/mcp` без токена, з чужим, з префіксом токена, з порожнім, зі схемою `Basic`, без схеми, з хвостом після токена (`test_mcp_without_the_right_bearer_token_is_401`) | 401, `WWW-Authenticate: Bearer`, `{"error": "unauthorized"}`, токена в тілі немає | так, 7 випадків | так |
| GET `/mcp`, невідомий шлях, POST `/health` без токена | 401 | 401 | так |
| `tools/list` з токеном, `Accept: application/json, text/event-stream`, `MCP-Protocol-Version` | усі інструменти, кількість = `len(server.TOOLS)` | 11 = 11, ті самі назви | так |
| `tools/call get_day` з токеном | відповідь з бази (тимчасової) | `isError: false`, `entries: []` | так |
| `initialize` з `Host: calories-mcp.tail0000.ts.net` | 200 (захист rebinding вимкнено) | 200 | так |
| `GET /health` без токена | 200, лише `{"status": "ok"}` | так | так |
| Старт без токена, з порожнім, з 31 символом | вихід ≠ 0, у stderr `CALORIES_MCP_TOKEN` і «32», значення немає, не слухає порт | вихід 2, так | так |
| Токен з пробілом у кінці, на початку, з `\n` по краях, з табуляцією й `\r\n` (`test_load_token_strips_whitespace_at_both_ends`, `test_a_padded_token_still_lets_the_stripped_token_through`) | `load_token()` повертає обрізаний токен, `initialize` з ним — 200 | так, 4 випадки; 200 | так |
| 31 символ у пробілах по краях (`test_the_length_check_applies_to_the_stripped_token`) | `ConfigError` з `CALORIES_MCP_TOKEN` | так | так |
| Токен ≥32 символи з типографською лапкою, кирилицею, пробілом, табуляцією, DEL усередині (`test_load_token_refuses_a_token_that_is_not_printable_ascii`, `test_startup_refuses_a_token_that_is_not_printable_ascii`) | `ConfigError` з `CALORIES_MCP_TOKEN`, «printable ASCII», `calories-mcp-token`, без значення; `run()` — вихід 2, не слухає порт | так, 5 + 5 випадків | так |
| Поганий порт (`abc`, `0`, `70000`) | вихід ≠ 0, у stderr `CALORIES_MCP_PORT` | так | так |
| `calories-mcp-token` двічі | один рядок, ≥32 символи, різні | 43 символи, різні | так |
| Журнали під час запитів з чужим, без і з правильним токеном (DEBUG) | ні токена, ні `authorization` | немає | так |
| Websocket без токена / з чужим | закрито з 1008, до застосунку не доходить | так | так |
| `main([])` і `main(["--http"])` | stdio і `remote.run()` | так | так |
| `uv run pytest` | усе зелене | 437 passed (було 389; 421 до рев'ю) | так |
| `uv run ruff check .`, `uv run ruff format --check .` | чисто | чисто | так |

### Живий запуск (вручну, 13.12.2026)

`CALORIES_MCP_TOKEN=<40 випадкових символів, згенеровано в shell, не виводився> CALORIES_MCP_DB=<тимчасовий файл> CALORIES_MCP_PORT=<вільний порт> uv run calories-mcp --http` на 127.0.0.1, у фоні; після перевірок процес зупинено.

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| `curl /health` | 200 | 200, `{"status":"ok"}` | так |
| POST `/mcp` без токена | 401 | 401 | так |
| `tools/list` з токеном | 11 інструментів | 11 | так |
| Токен і `authorization` у stdout/stderr | немає | 0 збігів; stdout порожній | так |
| Старт з порожнім `CALORIES_MCP_TOKEN` | повідомлення з назвою змінної, вихід ≠ 0 | «CALORIES_MCP_TOKEN is not set…», вихід 2 | так |
| `calories-mcp` по stdio: `initialize` + `tools/list` | 11 інструментів, як до B1 | 11 | так |

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | 1, `high` | `load_token` перевіряв лише довжину: токен з пробілом по краях (`CALORIES_MCP_TOKEN=<43 символи> ` в env_file), з не-ASCII (типографські лапки, кирилиця) чи з пробілом усередині запускав сервер, а потім кожен запит до `/mcp` отримував 401 без пояснення (h11 обрізає пробіли по краях значення заголовка; не-ASCII в заголовку не надіслати). Тепер токен обрізається (як `USDA_FDC_API_KEY`, D11), а символи поза `!`..`~` — `ConfigError`, вихід 2 | `test_load_token_strips_whitespace_at_both_ends` (4), `test_a_padded_token_still_lets_the_stripped_token_through`, `test_the_length_check_applies_to_the_stripped_token`, `test_load_token_refuses_a_token_that_is_not_printable_ascii` (5), `test_startup_refuses_a_token_that_is_not_printable_ascii` (5); на старому коді впали всі 16 | виправлено |
| — | 2, `medium` | Нових зауважень немає | — | чисто |

`/simplify` перед рев'ю: 9 спрощень застосовано (коміт `refactor(http): …`), поведінка без змін; заміну власного `BearerAuth` на `token_verifier` SDK не взято — змінила б тіло 401 і 404 на невідомих шляхах, потребує фіктивного `issuer_url` і розвела б calories-mcp з garmin-mcp.
