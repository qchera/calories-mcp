# Журнал задачі B3 — щоденний бекап бази

- Гілка: `feat/b3-daily-backup`
- Рішення: D13, D15 ([`DECISIONS.md`](../DECISIONS.md))
- Стан: у репозиторії готово, B3 перенесено в [`backlog-closed.md`](./backlog-closed.md) після локальної перевірки відновлення. Таймер на сервері встановлює власник (runbook, розділ 10.1) — **на сервері не перевірено**.

## Очікуваний результат

- `src/calories_mcp/backup.py` і `calories-mcp-backup = "calories_mcp.backup:main"` у `[project.scripts]`; без нових залежностей і змінних: джерело — `CALORIES_MCP_DB` через `db.db_path()`, тека й кількість — опції `--dir` (типово `<тека бази>/backups`) і `--keep` (типово 14).
- Копія через `sqlite3.Connection.backup` з живої бази — узгоджена, поки сервер пише (WAL); джерело не мігрується й не змінюється; немає файлу бази — повідомлення в stderr, код ≠ 0, нічого не створено.
- Тимчасовий файл у теці бекапів → `PRAGMA integrity_check` = `ok` (інакше тимчасовий файл видаляється, код ≠ 0) → атомарне перейменування на `calories-YYYY-MM-DD.db` за київською датою; повтор того ж дня замінює файл; тека 700, файли 600; копія самодостатня (`journal_mode=DELETE`).
- Ротація: 14 найновіших `calories-YYYY-MM-DD.db`, інші файли не чіпаються, щойно створений не видаляється. Журнал — stderr: назва, розмір, скільки видалено, без вмісту щоденника.
- `deploy/systemd/calories-mcp-backup.service` (`oneshot`, root, `docker compose -f /opt/calories-mcp/deploy/docker/compose.yaml run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp`, `WorkingDirectory=/opt/calories-mcp`) і `.timer` (`OnCalendar=*-*-* 03:30:00 Europe/Kyiv`, `Persistent=true`, `RandomizedDelaySec`). `compose run` зберігає захист сервісу (`read_only`, 10002, bind `/data`).
- Тести: `tests/test_backup.py` (без мережі) і нові перевірки юнітів у `tests/test_deploy.py`.
- «Готово, коли» з беклогу: відновлення з копії в тестовому контейнері дає ті самі записи — `get_day` на копії = `get_day` живого сервера.

## Що зроблено

- `backup.py`: `make_backup(source, directory, keep, day)` і `rotate(directory, keep, protect)`; `main()` з `argparse` (`--dir`, `--keep` ≥ 1). Джерело відкривається `file:…?mode=ro` (URI): так з'єднання не може ні мігрувати, ні перемкнути журнал, ні зробити checkpoint у файл бази (звичайне з'єднання, закрите останнім, переносить WAL у файл — тоді змінився б і вміст, і mtime). Тимчасовий файл — `tempfile.mkstemp` (600) у тій самій теці, тож `os.replace` атомарний.
- Відоме: з'єднання лише для читання до WAL-бази без `-wal`/`-shm` створює їх порожніми й не видаляє. Сам файл бази не змінюється; наступне з'єднання сервера їх використає. Записано в DESIGN і runbook.
- Юніти `deploy/systemd/`, runbook `docs/deploy/hetzner.md` — розділ 10 «Бекап (B3)» (встановлення, перший запуск, забрати на Mac, відновлення), розділ 11 «Відкат» (як прибрати таймер; копії не видаляються без рішення власника), нотатки в «Оновлення коду», «Після деплою», «Що перевірено локально».
- `docs/DESIGN.md` — підрозділ «Бекап (B3)»; `CLAUDE.md` — команда `uv run calories-mcp-backup`; `BACKLOG.md` → `backlog-closed.md`; `ROADMAP.md` — етап B зроблено, далі C.

## Перевірки (локально, Mac, Docker 29.10.1, 13.12.2026)

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| backup API на WAL-базі (SQLite 3.54.1, `mode=ro`) з відкритою транзакцією запису в іншому з'єднанні | копія = закомітоване; файл бази не змінено | копія має лише закомітовані рядки; mtime файлу бази той самий | так |
| `uv run pytest tests/test_backup.py` | усе зелене | 20 passed | так |
| `uv run pytest` | усе зелене | 478 passed (було 453: +20 `test_backup.py`, +5 `test_deploy.py`) | так |
| `uv run ruff check .`, `uv run ruff format --check .` | чисто | чисто | так |
| Мутації (по одній, файли відновлено): `--entrypoint calories-mcp`; без `--rm`; `Environment=CALORIES_MCP_TOKEN=…` у service; без `Persistent=true`; `OnCalendar` в `UTC`; без `?mode=ro`; без `journal_mode = DELETE`; без захисту щойно записаного файлу; ротація в зворотному порядку; без `integrity_check`; без видалення тимчасового файлу | кожна — падіння тестів | 11 з 11: по 1 failed | так |
| `docker build` (образ `calories-b3-test:local`) | успішно | успішно; 261 МБ, `10002:10002`, arm64 | так |
| Сервер: `docker run --read-only --tmpfs /tmp --cap-drop ALL --no-new-privileges --user 10002:10002 -v <scratch>/b3-data:/data`, токен випадковий (не виводився, лише у файлі 600), `-p 127.0.0.1:<вільний порт>` лише для тесту | `healthy` | `healthy` | так |
| Через MCP HTTP: `save_food` ×2 (синтетичні), `log` сьогодні (2 позиції) і вчора (1), `get_day` | записи є | `2026-12-13`: 2 записи, 354,3 ккал; `2026-12-12`: 1 запис, 57,9 ккал | так |
| Бекап, поки сервер працює і в контейнері сервера відкрита транзакція запису (`BEGIN IMMEDIATE; DELETE FROM entries`): `docker run --rm --read-only --user 10002:10002 -v <dir>:/data --entrypoint calories-mcp-backup` | код 0, файл дня | код 0; `calories-mcp-backup: wrote calories-2026-12-13.db (65536 bytes) in /data/backups; removed 0 old backup(s)`; тека `drwx------`, файл `-rw-------` | так |
| Відновлення: копія в окрему scratch-теку, другий контейнер з `CALORIES_MCP_DB=/data/calories-2026-12-13.db`, `get_day` сьогодні й учора | однаково з живим сервером | `cmp` обох JSON — однакові байт у байт (незакомітований `DELETE` у копію не потрапив) | так |
| Живий сервер після бекапу | без змін | `get_day` = той самий JSON | так |
| Логи обох контейнерів | без токена, `Authorization`, назв продуктів, traceback | 0 / 0 / 0 / 0 (25 і 13 рядків) | так |
| `docker compose run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp` (scratch-копія `compose.yaml`: `env_file` → порожні scratch-файли, bind → scratch-тека, образ `calories-b3-test:local`, проєкт `-p calories-b3-test`) | код 0, файл дня замінено | `config --quiet` OK; код 0, `wrote calories-2026-12-13.db …`; тимчасовий контейнер `…-run-…` видалено (`--rm`) | так |
| Захист одноразового контейнера Compose (`run -d … --entrypoint sleep calories-mcp 60`, `docker inspect`) | як у сервісу | `User=10002:10002`, `ReadonlyRootfs=true`, `CapDrop=[ALL]`, `no-new-privileges:true`, `Tmpfs /tmp`, 256 МБ, `PidsLimit=128`, `PortBindings` порожньо, логи 10m×3, лише мережа проєкту, bind `<scratch> → /data`; `restart` = `no`; `touch /x` → `Read-only file system`, `/data` — запис працює; у змінних лише назви без секретів (порожній `env_file`) | так |
| `compose run … calories-mcp --dir /data/before-restore` (крок 1 відновлення в runbook) | аргумент доходить до скрипта | `wrote calories-2026-12-13.db … in /data/before-restore` | так |
| `systemd-analyze calendar "*-*-* 03:30:00 Europe/Kyiv"` у `ubuntu:24.04` (systemd 255.4-1ubuntu8.19) | вираз валідний, 03:30 за Києвом | `Normalized form: *-*-* 03:30:00 Europe/Kyiv`; наступні — 01:30 UTC (зима); від 2027-03-27 — 00:30 UTC (літо) | так |
| `systemd-analyze verify` обох юнітів | без помилок | без заглушок — лише «`docker.service` not found», «`/usr/bin/docker` is not executable» (Docker у тестовому контейнері немає); із заглушками `docker.service` і `/usr/bin/docker` — код 0, без повідомлень | так |
| Прибирання | нічого `calories-b3-test*` не лишилось | контейнери `calories-b3-test-server`, `-restore`, `-backup`, `-seed`, `-chown`, `-systemd` і `…-run-…` видалено; мережа `calories-b3-test_calories-mcp` — `down`; образ `calories-b3-test:local` видалено; scratch-теки з даними й файл токена видалено. `ubuntu:24.04` і `alpine:3` були й до задачі — лишилися | — |

Звідки факти: `Connection.backup` — документація CPython 3.12 (Context7, `/python/cpython`, v3.12.16): «Works even if the database is being accessed by other clients»; часовий пояс в `OnCalendar=` — `man systemd.time` і `calendarspec.c` (Context7, `/systemd/systemd`), підтверджено `systemd-analyze calendar` вище.

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | 1, `high` | Runbook 10.1 після `git pull` ставив і вмикав таймер, але не перезбирав образ: на сервері з B2 `compose run … --entrypoint calories-mcp-backup` запускав старий `calories-mcp:local` без скрипта — кожен запуск падав би (`executable file not found`). Тепер після `git pull` і до `enable --now`: `… up -d --build`, `… ps`, `… run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp --help` (перевірка, що скрипт в образі; usage `calories-mcp-backup [-h] [--dir DIR] [--keep KEEP]` звірено з `uv run calories-mcp-backup --help`) | `test_the_timer_is_enabled_only_after_the_image_is_rebuilt` (у розділі `### 10.1.` рядок `… up -d --build` між `git pull` і `enable --now …timer`); на старому runbook упав: `no line matching '^… up -d --build\\b'` | виправлено |
| 2 | 1, `high` | Крок 1 відновлення (10.3) писав у фіксовану `--dir /data/before-restore`: друге відновлення того ж дня замінило б `calories-<сьогодні>.db` (`make_backup` замінює файл дня) — зникла б єдина копія стану до першого відновлення. Тепер `--dir "/data/before-restore-$(date +%Y%m%d-%H%M%S)"` — своя тека на кожен запуск; у runbook дописано, що ротація дивиться лише в теку `--dir` (`rotate(directory, …)` у `backup.py`), тож ці теки не видаляються самі й лежать, поки власник не прибере | `test_each_restore_snapshots_into_its_own_directory` (у розділі `### 10.3.` аргумент `--dir` команди з `--entrypoint calories-mcp-backup` починається з `/data/before-restore-` і містить `$(date +%Y%m%d-%H%M%S)`); на старому runbook упав: `'/data/before-restore'.startswith('/data/before-restore-')` → False | виправлено |
| — | 2, `medium` | Нових зауважень немає | — | чисто |

Перевірки виправлень (Mac, 13.12.2026):

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| Аргументи команди кроку 1 у `zsh -c` і `bash -c` (`printf "[%s]\n" …`) | `--dir` і один шлях | `[--dir]` `[/data/before-restore-20261213-230739]` в обох | так |
| Два запуски `uv run calories-mcp-backup --dir "<scratch>/before-restore-$(date +%Y%m%d-%H%M%S)"` з інтервалом 1 с на синтетичній базі | дві окремі теки 700, у кожній свій файл 600 | `before-restore-…230744` і `…230745`, обидві `drwx------`, файли `-rw-------`; scratch-теку видалено | так |
| `uv run pytest`; `uv run ruff check .`; `uv run ruff format --check .` | усе зелене | 480 passed (було 478: +2 `test_deploy.py`); чисто; чисто | так |
| На сервері: `--help` в образі після `up -d --build` | usage | **не перевірено** (на сервері не запускалось) | — |

## Не перевірено

- Таймер і сервіс на самому VPS (ставить власник, runbook 10.1): `list-timers`, перший запуск, `journalctl`, права копії від 10002 на хості. На Mac Docker Desktop показує власником bind-файлів користувача Mac, тож власника 10002 на хості тут не видно.
- Команда «забрати на Mac» (`ssh … 'sudo tar …' | tar -x`): чи питає `sudo` пароль у `deploy` без терміналу — невідомо; у runbook додано перевірку `sudo -n true`.
- Відновлення за кроками 10.3 на сервері (`stop`/`install`/`rm -wal -shm`/`start`) — локально перевірено лише відновлення в окремому контейнері.
- Збирання під x86.

## Відхилення від брифу

- Тест прав теки перевіряє лише саму теку бекапів (700): проміжні теки, створені з `parents=True` для довільного `--dir`, отримують права за umask — як у `db.connect()`. Типова тека `<тека бази>/backups` проміжних тек не має.
- Додано, чого не було в брифі: перевірка, що копія не перезапише саму базу (`--dir` = тека бази й ім'я збіглося; тест `test_a_backup_never_overwrites_the_database_itself`); `TimeoutStartSec=10min` у service; `Requires=`/`After=docker.service`.
