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

- `bot.py`: `load_token()` / `load_chat_id()` (обрізання пробілів; токен — `<цифри>:<≥30 символів [A-Za-z0-9_-]>`, chat id — ціле ≠ 0; після рев'ю PR #12 — лише додатне, id груп не приймаються, див. нижче); `TelegramApi.call(method, payload)` (POST JSON на `/bot<токен>/<метод>`; помилки — `TelegramUnavailable` для мережі, тайм-ауту, 5xx, нечитабельної відповіді і `TelegramError(code, description, retry_after)` для `ok: false`, обидві без URL і `from None`); `today_blocks` / `week_blocks` (блоки `heading`, `table`, `paragraph`); `Bot.poll()` (одне `getUpdates`), `Bot.step()` (обробка збоїв і паузи), `Bot.start()` (`setMyCommands`), `Bot.run()`, `main()`.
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

## Рев'ю PR #12 (code-review high, 14.12.2026)

Три знахідки, кожна — спершу тест, що падає на старому коді, потім виправлення.

| Знахідка | Тест(и) | До виправлення | Після | Статус |
| --- | --- | --- | --- | --- |
| 1а. Несподіваний виняток зупиняв `run()`: `is_file()` на `/data` з неправильним власником кидає `PermissionError` (Python 3.12 ігнорує лише ENOENT, ENOTDIR, EBADF, ELOOP); `offset` лише в пам'яті → після перезапуску те саме `/today` знову валить бота. Виправлення: `reply_blocks` ловить `OSError` поряд із `sqlite3.Error` (і для `is_file()`), відповідь — `READ_FAILED` | `test_an_unreadable_data_dir_gets_the_could_not_read_reply_and_the_loop_goes_on` | впав: `PermissionError: [Errno 13] Permission denied` вилетів зі `step()` | відповідь «Не вдалося прочитати щоденник…», у журналі `PermissionError` без тексту помилки, наступне повідомлення отримує довідку, `offset` = 7, пауз немає | виправлено |
| 1б. Останній рубіж: будь-який інший виняток під час обробки одного оновлення. Виправлення: у `poll()` навколо `handle(update)` — `except Exception` (`noqa: BLE001`), у журнал лише `type(error).__name__` (правило токена), далі наступне оновлення; `offset` уже зсунуто | `test_an_unexpected_handler_error_is_logged_by_type_and_the_loop_goes_on` (`HANDLERS["today"]` з читанням, що кидає `RuntimeError` з токеном у тексті) | впав: `RuntimeError: detail with 123456789:TEST-…` вилетів зі `step()` | `step()` не падає; `/week` з того самого пакета отримав відповідь; `offset` = 22 і наступний `getUpdates` іде з `offset: 22`; у журналі `RuntimeError`, немає ні тексту, ні секретної частини токена | виправлено |
| 2. `env_file` бота обов'язковий за замовчуванням, а Compose читає `env_file` усіх сервісів перед будь-якою командою → без `telegram.env` ламалися нічний бекап (`run --rm --no-deps … calories-mcp`) і `up` сервера. Виправлення: `- path: /etc/calories-mcp/telegram.env` + `required: false` (Compose ≥ 2.24); коментар у `compose.yaml`; runbook 12 — крок 12.0 «версія Compose ≥ 2.24» і що буде без файлу (бот — код 2 по колу в `… logs bot`, сервер і бекапи працюють) | `test_no_secret_values_in_compose` (оновлено), `test_only_the_bots_env_file_is_optional` (новий: `required: false` лише в бота, у сервера й сайдкара — ні; коментар називає 2.24) | обидва впали: `'- /etc/calories-mcp/telegram.env' != '- path: /etc/calories-mcp/telegram.env'`, `assert 'required: false' in '      - /etc/calories-mcp/telegram.env\n'` | зелені | виправлено |
| 2, перевірка Compose (Mac, Docker Compose v5.8.1, scratch-копія з підміненими шляхами, порожні `env` і `tailscale.env`, `telegram.env` немає) | `docker compose config --quiet` і `config --quiet calories-mcp` | стара форма: код 1, `env file …/telegram.env not found` — навіть коли названо лише `calories-mcp` (рев'ю підтверджено) | нова форма: код 0 в обох | так |
| 3. Нітпік [безпека]: від'ємний (груповий) chat id — щоденник читає кожен учасник групи, бо `handle` дивиться лише на `message.chat.id`. Виправлення: `load_chat_id` приймає лише додатне ціле (приватний чат власника); від'ємне — код 2 з назвою змінної, без значення | `test_a_group_chat_id_is_rejected_because_every_member_could_read_the_diary` (новий), `test_a_missing_or_invalid_env_var_exits_2_without_printing_it[…-100123]` і `[…-5]` (нові параметри); `test_valid_env_is_accepted_with_whitespace_trimmed` переписано з `-100123` на id власника | усі три впали: `Failed: must not run` (бот запускався з груповим id) | код 2, у stderr `CALORIES_MCP_TELEGRAM_CHAT_ID` і «private chat», значення немає | виправлено |

Документи: `DESIGN.md` (змінні — лише додатний chat id; `OSError` і рубіж для несподіваних винятків; необов'язковий `env_file`), runbook 12 (12.0, 12.1 — лише приватний чат, таблиця симптомів: код 2 і при відсутньому `telegram.env`, рядок `handling an update failed`), рядок про `load_chat_id` вище в цьому журналі.

Перевірки: `uv run pytest` — 533 passed (було 527: +3 `test_bot.py` нові тести, +2 параметри, +1 `test_deploy.py`); `uv run ruff check .`, `uv run ruff format --check .` — чисто.

Не перевірено: версія Compose на VPS (власник — runbook 12.0, `sudo docker compose version` ≥ 2.24); справжній `run --rm --no-deps` бекапу без `telegram.env` (локально перевірено лише `config`, ширше збирання образу в scratch-копії не робилось).

## Рев'ю PR #12, раунд 2 (code-review medium, 14.12.2026)

| Знахідка | Тест | До виправлення | Після | Статус |
| --- | --- | --- | --- | --- |
| Бот у контейнері — PID 1 (exec-форма `entrypoint`), ядро не доставляє PID 1 сигнал зі стандартною обробкою, а `main()` ловив лише `KeyboardInterrupt` → кожен `docker compose stop` / `up -d --force-recreate bot` чекав 10 с і вбивав SIGKILL (код 137), `finally: api.close()` не виконувався. Виправлення в коді: `main()` ставить `signal.signal(SIGTERM, stop_on_sigterm)`, обробник кидає `Terminated(KeyboardInterrupt)` → той самий шлях, що Ctrl+C: рядок `calories-mcp-bot stopped (SIGTERM)`, `api.close()`, код 0. `init: true` не додано: з обробником у коді він нічого не дає (бот не породжує дочірніх процесів, яких треба збирати) | `test_sigterm_stops_the_bot_cleanly_closing_the_client` (у підміненому `run()` перевіряє, що обробник SIGTERM встановлено, і викликає його напряму — справжній сигнал зі стандартною обробкою вбив би pytest; попередній обробник відновлюється) | впав: `AssertionError: no SIGTERM handler installed: <Handlers.SIG_DFL: 0>` | `main()` повертається (код 0), `close()` викликано один раз, у журналі рівно один рядок `calories-mcp-bot stopped (SIGTERM)` | виправлено |
| Перевірка справжнім сигналом (scratch-скрипт: `main()` з вигаданим токеном, `run()` блокується на `recv()` сокета, `kill -TERM`) | — | — | `calories-mcp-bot stopped (SIGTERM)`, `closed`, код 0, 0,10 с після сигналу | так |

Перевірки: `uv run pytest` — 534 passed (було 533, +1 тест); `uv run ruff check .`, `uv run ruff format --check .` — чисто.

Не перевірено: справжній `docker compose stop bot` (бот як PID 1 у контейнері, час зупинки) — локально процес не був PID 1; логіка обробника та сама, але сам виміряний час у контейнері — за власником на VPS.

## Ручна перевірка власником (Mac, 14.12.2026)

Бот запущено на Mac (`uv run calories-mcp-bot`) на свіжій копії бази з сервера (`calories-mcp-backup` о 00:57, потім `tar` за runbook 10.2), токен — через `read -rs`. Власник надсилав команди з телефона, Claude звіряв із `get_day` / `get_week` через конектор.

| що | очікувано | фактично |
| -- | --------- | -------- |
| chat id лишився шаблоном `ваш_chat_id` | вихід 2, назва змінної, без значення | так: «CALORIES_MCP_TELEGRAM_CHAT_ID must be the positive id…», значення не показано |
| старий `/start` з проби C1 | підказка з командами | так |
| `/today` (14.12, записів ще немає) | текст «записів немає», без таблиці | так |
| `/week` (08.12–14.12) | 13.12 і середні = `get_week`: 3054.6 · 167.8 · 110.6 · 350.0 | збігається (власник) |

Не перевірено наживо: таблиця позицій у `/today` (за 14.12 записів ще не було) — перевірити на VPS після першого запису; повідомлення з чужого акаунта (покрито тестом).
