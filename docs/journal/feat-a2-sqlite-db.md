# Журнал задачі A2 — база SQLite і міграції

- PR: #2 (https://github.com/qchera/calories-mcp/pull/2)
- Гілка: `feat/a2-sqlite-db`

## Що зроблено

- База SQLite (`db.py`), схема `migrations/0001_init.sql`, дати за `Europe/Kyiv` (`dates.py`). Подробиці й перевірки — запис A2 у [`backlog-closed.md`](./backlog-closed.md).
- Раунд `/simplify`: `normalize_key()` у `text.py` і колонка `recipes.name_key` (унікальна назва рецепта без огляду на регістр і пробіли, і для кирилиці); тригери, що оновлюють `updated_at`; `diary_stamp()` для пари `(eaten_on, eaten_at)` за Києвом; `food_aliases` як `WITHOUT ROWID`; перевірки `>= 0` для калорій і макросів у записах.
- Не взято з `/simplify`:
  - `CaloriesError` як звичайний `Exception` з обгорткою інструментів — така обгортка в PR #1 губила повідомлення помилки в `async def` інструментах; лишається підкласом `ToolError`.
  - `strptime` замість регулярного виразу для дат — `strptime("%Y-%m-%d")` приймає `2026-1-5`, а формат має бути строго `YYYY-MM-DD`.

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | `/code-review high`, 13.12.2026 | Гонка міграцій: `migrate()` читав `PRAGMA user_version` поза транзакцією, а скрипт відкривався відкладеним `BEGIN`; два процеси на новій базі обидва бачили версію 0, і другий падав з `table foods already exists`. Виправлено: кожна міграція — окрема транзакція `BEGIN IMMEDIATE`, версія читається вдруге вже під блокуванням, інструкції скрипту виконуються по одній (`executescript` спершу робить `COMMIT` відкритої транзакції). Очікування блокування — явний `timeout=BUSY_TIMEOUT_S` (5 с; таке саме типове значення в `sqlite3.connect`, тепер воно зафіксоване). | `tests/test_db.py::test_migrate_after_another_connection_migrated_is_a_no_op`, `tests/test_db.py::test_connect_waits_for_a_locked_database` | виправлено; перший тест падав до виправлення (`sqlite3.OperationalError: table foods already exists`) і проходить після. Другий падав лише через відсутню константу — тайм-аут 5000 мс був і раніше. Окремо два справжні процеси на базі, вже переведеній у WAL: 40 з 40 запусків падали на старому коді, 0 з 40 на новому |
| 2 | `/code-review high`, 13.12.2026 | Файл міграції з неправильним іменем (`0002_add-index.sql`) мовчки пропускався. Виправлено: будь-який `*.sql` не за шаблоном — `RuntimeError` (помилка пакування, яку бачить розробник, а не модель, тому не `CaloriesError`); інші файли ігноруються. | `tests/test_db.py::test_misnamed_migration_file_fails`, `tests/test_db.py::test_non_sql_entries_in_migrations_are_ignored` | виправлено; перший тест падав до виправлення (`DID NOT RAISE RuntimeError`) і проходить після |
| 3 | `/code-review high`, 13.12.2026 | Гонка при першому запуску: між `exists()` і `mkdir(parents=True)` теку міг створити інший процес, і було `FileExistsError`. Виправлено: `mkdir(mode=0o700, parents=True)`, `FileExistsError` ігнорується; `chmod 0o700` лише для теки, яку створив цей виклик (чужу теку, наприклад задану через `CALORIES_MCP_DB`, не чіпаємо). | `tests/test_db.py::test_connect_when_another_process_creates_the_directory_first`, `tests/test_db.py::test_connect_creates_a_private_directory` | виправлено; тест падав до виправлення (`FileExistsError: [Errno 17] File exists`) і проходить після; тест на права 700 нової теки лишився зеленим |
| 4 | перевірка виправлень, 13.12.2026 | Два справжні процеси на зовсім новому файлі: `PRAGMA journal_mode = WAL` у `connect()` падає з `database is locked` (у 39–40 з 40 запусків), бо ця зміна режиму журналу не чекає на блокування. До виправлення №3 цю помилку приховувала гонка теки. Виправлено (рішення власника — обмежений повтор): `connect()` спершу читає `PRAGMA journal_mode` і, якщо там уже `wal`, нічого не міняє; інакше пробує перейти на WAL і на `database is locked` повторює кожні 50 мс, поки не мине `BUSY_TIMEOUT_S` (за `time.monotonic`), а тоді віддає помилку. Відтворюється детерміновано: інше з'єднання тримає блокування запису (`BEGIN IMMEDIATE`) — тоді зміна режиму падає одразу; під `BEGIN EXCLUSIVE` чи спільним блокуванням вона чекає на тайм-аут як слід. | `tests/test_db.py::test_connect_waits_to_switch_a_new_database_to_wal` | виправлено; тест падав до виправлення (`sqlite3.OperationalError: database is locked` у `PRAGMA journal_mode = WAL`) і проходить після. Скрипт із двома процесами на зовсім новому файлі: 40 з 40 запусків падали на старому коді, 0 з 40 на новому; на базі, вже переведеній у WAL, — 0 з 40 |

Повторне рев'ю `/code-review medium` (13.12.2026) після виправлень 1–4 — нових зауважень немає.
