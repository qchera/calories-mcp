# Журнал задачі C2 — `/today` і `/week` у Telegram

- Гілка: `feat/c2-today-week`
- Рішення: D6, D16 ([`DECISIONS.md`](../DECISIONS.md)); формат повідомлень — C1 ([`DESIGN.md`](../DESIGN.md), «Telegram-бот (етап C)»)
- Стан: у репозиторії готово. C2 **не закрито**: «готово, коли» перевіряє власник наживо (runbook, розділ 12.4); після цього пункт переноситься в [`backlog-closed.md`](./backlog-closed.md).

## Очікуваний результат

- Новий модуль `src/calories_mcp/bot.py` і команда `calories-mcp-bot` у `[project.scripts]`; без нових залежностей (Bot API напряму через `httpx2`, D16), без LLM, без запису в базу (D6).
- Змінні лише `CALORIES_MCP_TELEGRAM_TOKEN`, `CALORIES_MCP_TELEGRAM_CHAT_ID` (D16) і наявна `CALORIES_MCP_DB`; немає чи непридатна — stderr з назвою змінної без значення, код 2.
- Long polling `getUpdates` (`timeout=50`, `allowed_updates=["message"]`), `offset` за кожне оновлення; на чужий chat id — жодної відповіді й жодного виклику API, крім наступного `getUpdates`.
- `/today` — таблиця позицій `get_day` за київською датою з жирним рядком суми; `/week` — рядок на день `get_week` і середні; порожній день — текст; інше — довідка. Цифри — ті, що повертають `get_day`/`get_week`, лише відформатовані; невідоме — «—».
- База — лише для читання, нове з'єднання на команду. Токен не потрапляє в журнали ні за яких збоїв; збої Telegram не зупиняють цикл, 401 — вихід ≠ 0.
- Третій сервіс Compose `bot`, тести в `tests/test_deploy.py`, розділ runbook.

## Що зроблено

- `bot.py`: `load_token()` / `load_chat_id()` (обрізання пробілів; токен — `<цифри>:<≥30 символів [A-Za-z0-9_-]>`, chat id — ціле ≠ 0, від'ємне допустиме для груп); `TelegramApi.call(method, payload)` (POST JSON на `/bot<токен>/<метод>`; помилки — `TelegramUnavailable` для мережі, тайм-ауту, 5xx, нечитабельної відповіді і `TelegramError(code, description, retry_after)` для `ok: false`, обидві без URL і `from None`); `today_blocks` / `week_blocks` (блоки `heading`, `table`, `paragraph`); `Bot.poll()` (одне `getUpdates`), `Bot.step()` (обробка збоїв і паузи), `Bot.start()` (`setMyCommands`), `Bot.run()`, `main()`.
- Округлення для показу: усі числа з одним знаком після крапки (`f"{x:.1f}"`) — це рівно значення `get_day`/`get_week` (вони вже `round1`), тож сума дня дорівнює сумі показаних позицій, як у `get_day`. Варіант «ккал цілими» з брифу не взято: тоді показана сума могла б розходитися з сумою показаних позицій на ±1 (наприклад, 100.4 + 100.4 → 100 + 100, а сума 200.8 → 201). Рецепт, записаний порціями (грамів немає), — «1.5 порц.»; комірка грамів у рядку «Разом» — невидима (у `RichBlockTableCell` `text` необов'язковий: «If omitted, then the cell is invisible»).
- Під таблицею `/today` — абзац, коли є позиції з невідомим нутрієнтом (у сумі лише відомі); під `/week` — за скільки днів із записами середнє і скільки днів неповні. Дні тижня без записів показано з нулями — так їх повертає `get_week`.
- Токен: логери `httpx2`, `httpcore2`, `httpx`, `httpcore` → `WARNING` у `TelegramApi.__init__` (на `INFO` httpx2 пише `HTTP Request: POST https://api.telegram.org/bot<токен>/…`); у журнал іде лише тип винятку чи HTTP-код.
- Compose: сервіс `bot` (той самий `build`/`image`, `entrypoint: ["calories-mcp-bot"]`, `healthcheck: disable: true`, мережа `calories-mcp-bot`, `env_file: /etc/calories-mcp/telegram.env`, `CALORIES_MCP_DB`, `TZ`, `read_only`, `tmpfs /tmp`, `cap_drop: ALL`, `no-new-privileges`, `10002:10002`, bind `/data`, логи 3 × 10 МБ, 256 МБ, `pids_limit: 64`, `unless-stopped`, без `ports:`).
- Runbook `docs/deploy/hetzner.md` — розділ 12 (токен і chat id без аргументів команд, файл змінних, запуск, перевірки з телефона, обслуговування й діагностика) і рядок у «Як це влаштовано». `DESIGN.md` — підрозділ «`/today` і `/week` (C2)»; `CLAUDE.md` — команда `uv run calories-mcp-bot`.

## Рішення в межах задачі

| Питання | Вибір | Чому |
| --- | --- | --- |
| Округлення | один знак скрізь, крапка | рівно цифри `get_day`/`get_week`; сума = сума показаних позицій |
| `env_file` бота | окремий `/etc/calories-mcp/telegram.env` | токена бота немає в середовищі MCP-сервера, а bearer-токена й ключа USDA — у бота |
| Мережа бота | власна bridge `calories-mcp-bot` | потрібен лише вихід в інтернет; до `:8000` сервера й до сайдкара доступу немає |
| Bind `/data` | доступний для запису, з'єднання `mode=ro` | з'єднанню лише для читання до WAL-бази потрібен `-shm` (див. перевірку нижче) |
| HEALTHCHECK | вимкнено, свого немає | образ опитує `/health` сервера — бот завжди був би `unhealthy`; падіння ловить `restart`, збої Telegram журналюються в циклі, а файл-«серцебиття» не довів би більше, ніж `… logs bot` |
| 401 у `getUpdates` | вихід з кодом 1 | токен відкликано; `unless-stopped` перезапускатиме з наростаючою паузою Docker, у журналі — зрозуміла причина |
| Текст бота | українською | читає лише власник; ідентифікатори й журнали — англійською |

## Перевірки (Mac, 14.12.2026)

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| `uv run pytest` | усе зелене | 527 passed (було 480: +38 `tests/test_bot.py`, +9 `tests/test_deploy.py`) | так |
| `uv run ruff check .`, `uv run ruff format --check .` | чисто | чисто | так |
| 1. Чужий chat id (`test_an_update_from_another_chat_gets_no_reply_and_the_offset_advances`) | 0 `sendRichMessage`/`sendMessage`, лише `getUpdates`; `offset` = 43 після id 41, 42; у журналі немає тексту й id | так | так |
| 2. `/today` (`test_today_table_equals_get_day`, `test_today_shows_an_unknown_nutrient_as_a_dash_never_zero`, `test_today_table_shape_is_what_telegram_accepts`) на 4 позиціях (одна з `protein=None`, один рецепт порціями, назва з `\|` і `*`) | комірки = `get_day` після `.1f`, «—» для `None`, «1.5 порц.», «Разом» жирне | так | так |
| 3. `/week` (`test_week_rows_and_averages_equal_get_week`) | 7 рядків і середні = `get_week`, «із записами: 3» | так | так |
| 4. Порожній день (`test_an_empty_day_is_a_text_line_not_an_empty_table`, також тиждень і відсутній файл бази) | лише `paragraph`, без `table`; файл бази не створюється | так | так |
| 5. Змінні (`test_a_missing_or_invalid_token_exits_2_without_printing_it` ×7, `test_a_missing_or_invalid_chat_id_exits_2_without_printing_it` ×7) | код 2, назва змінної в stderr, значення немає, stdout порожній | так | так |
| 6. Токен ніде (`test_the_token_is_never_logged`): `setMyCommands`, опитування з двома відповідями, `ConnectError` і `ReadTimeout` з токеном у тексті винятку, 502 з токеном у тілі, не-JSON, збій надсилання, 409, 401; журнал на `DEBUG` | ні токена, ні його секретної частини, ні `api.telegram.org` у caplog, stderr, stdout; 401 → код 1 | так | так |
| 6а. Контрольний (`test_without_quieting_httpx2_would_log_the_token`) | з логером `httpx2` на `DEBUG` токен у журналі є — тобто тест 6 ловить витік | так | так |
| 7. Лише читання (`test_the_bot_connection_is_read_only`, `test_commands_leave_the_database_unchanged`) | `DELETE` → `attempt to write a readonly database`; байти файлу бази й кількість записів після `/today`, `/week`, довідки — ті самі | так | так |
| Мутації `bot.py` (по одній, файл відновлено): без `quiet_http_logs()`; без перевірки chat id; без `?mode=ro`; `str(error)` замість типу; `None` → «0.0»; без зсуву `offset`; без виходу на 401 | кожна — падіння тестів | 7 з 7 (1, 1, 1, 1, 3, 2, 1 failed) | так |
| Кроки 6 тестів в одному прогоні з `test_usda.py` | `test_usda` не ламається від рівнів логерів | спершу впав `test_request_log_lines_do_not_hold_the_key` (рівень `httpx2` лишався `WARNING` на весь процес); додано autouse-фікстуру, що повертає рівні; 527 passed | так |
| Чи потрібен запис у bind: WAL-база, тека й файл лише для читання, `mode=ro` (Python 3.12 sqlite3) | без `-shm` — не відкривається | без `-shm`: `attempt to write a readonly database`; коли `-shm` уже є — читає | так |
| `docker compose config --quiet` (scratch-копія `compose.yaml` з порожніми scratch-файлами змінних, проєкт `calories-c2-test`) | валідний; `bot` без `ports`, `healthcheck.disable: true` | так; `entrypoint [calories-mcp-bot]`, `read_only`, `10002:10002`, мережа `calories-mcp-bot` | так |
| Образ (`docker build`, тимчасовий тег, потім видалено): `calories-mcp-bot` у контейнері `--read-only --cap-drop ALL --user 10002:10002` без змінних | код 2, назва змінної | `CALORIES_MCP_TELEGRAM_TOKEN is not set…`, код 2; з `CHAT_ID=abc` — `…must be an integer chat id.`, код 2 | так |
| Той самий контейнер із вигаданим токеном (справжній запит до api.telegram.org) | 401 → код 1, токена в журналі немає | `setMyCommands failed: HTTP 401: Unauthorized`, `started; polling Telegram`, `Telegram rejected the bot token (401)…`, код 1; рядків із секретною частиною токена — 0 | так |
| Команда runbook 12.1 (`printf 'url = …' "$T" \| curl -s -K -`) з вигаданим токеном | curl бере URL зі stdin | `{"ok":false,"error_code":401,"description":"Unauthorized"}`; розбір `chat.id` на зразку JSON → `{4242}` | так |
| Справжній бот, телефон, таблиці в Telegram, сервер | — | **не перевірено** (немає справжнього токена; робить власник, runbook 12.3–12.4) | — |

Звідки факти Bot API: `core.telegram.org/bots/api/…` (Tavily extract, 14.12.2026) — `sendRichMessage`, `InputRichMessage` (рівно одне з `html`/`markdown`/`blocks`), `InputRichBlockParagraph` (`type: "paragraph"`, `text`), `InputRichBlockTable`, `RichBlockTableCell` (`align`, `valign` обов'язкові; без `text` комірка невидима), `getUpdates` (`offset`, `timeout`, `allowed_updates`), `setMyCommands`. `heading` (`size` 1–6) — з перевірки C1 наживо; сторінка `inputrichblockheading.md` віддала 404. httpx2 2.18.1 — за кодом у `.venv` (логери `httpx2`/`httpcore2`, `Client.post(json=…)`, ієрархія винятків).

## Не перевірено

- Живий бот: вигляд таблиць `/today` і `/week` на телефоні, меню команд, відповідь на чужий акаунт, робота на VPS (runbook 12.3–12.4, робить власник).
- Збирання під x86 і `up -d --build` справжнього `compose.yaml` (два сервіси з тим самим `build`/`image` — друге збирання з кешу; локально перевірено лише `config`).
- Поведінка Telegram на 409 і 429 — лише на `MockTransport`.

## Відхилення від брифу

- Логери в httpx2 називаються `httpx2` і `httpcore2`, а не `httpx`/`httpcore`, як у брифі; бот гасить усі чотири.
- Округлення — один знак і для ккал (не цілі), причина — вище.
- Порожній тиждень (жодного дня із записами) теж дає один абзац, не таблицю з нулями — бриф казав лише про порожній день.
- Додано, чого не було в брифі: пауза `retry_after` на 429 (до 300 с), окрема пауза 30 с на 409; текст замість таблиці, коли файлу бази ще немає (без створення файлу); абзаци-примітки про невідомі значення під таблицями; тест runbook, що URL з токеном іде в curl лише через stdin.
