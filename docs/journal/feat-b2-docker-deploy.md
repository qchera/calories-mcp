# Журнал задачі B2 — Docker Compose з вузлом Tailscale Funnel на VPS

- PR: #8
- Гілка: `feat/b2-docker-deploy`
- Стан: частина в репозиторії готова; задача B2 лишається відкритою в [`BACKLOG.md`](../BACKLOG.md), бо «готово» — це `get_day` з телефона через конектор, а живий деплой робить власник.

## Очікуваний результат

- `Dockerfile` (uv multi-stage, `python:3.12.16-slim-trixie`, uv 0.13.14, як у garmin-mcp): користувач `10002:10002`, `ENTRYPOINT ["calories-mcp", "--http"]`, HEALTHCHECK через `urllib` на `/health`, тека `/data` в образі від 10002 з правами 700; секретів в образі немає.
- `.dockerignore` — список дозволеного: `*`, потім лише `pyproject.toml`, `uv.lock`, `README.md`, `LICENSE`, `src`; усередині `src` виключено кеші, `.env*`, `*.db`, `*.db-*`, `*.sqlite*`. `.env`, база, `backups`, `.venv`, `.git` у контекст не потрапляють.
- `deploy/docker/compose.yaml`: проєкт `calories-mcp`, власна bridge-мережа `calories-mcp`, сервіси `tailscale` (`hostname: ts-calories-mcp`, `TS_HOSTNAME: calories-mcp`, `--advertise-tags=tag:calories-mcp`) і `calories-mcp` (`read_only`, `tmpfs /tmp`, `cap_drop: ALL`, `no-new-privileges`, user 10002, `TZ: Europe/Kyiv`, `CALORIES_MCP_DB=/data/calories.db`, `CALORIES_MCP_HOST=0.0.0.0`, `CALORIES_MCP_PORT=8000`, bind **теки** `/var/lib/calories-mcp` → `/data` з `create_host_path: false`); в обох `mem_limit: 256m`, `pids_limit`, `restart: unless-stopped`, однаковий блок `logging` (json-file, 10m × 3); `ports:` немає ніде; секрети — лише `env_file` у `/etc/calories-mcp`.
- `deploy/docker/serve.json` — Funnel на `http://calories-mcp:8000`; `deploy/tailscale-policy-snippet.hujson` — `tag:calories-mcp` у `tagOwners` і `nodeAttrs` funnel, без змін для `tag:realbaza` і `tag:garmin-mcp`.
- У slim-образі працює `ZoneInfo("Europe/Kyiv")`. Якщо ні — зупинитися й спитати власника (системний `tzdata` чи PyPI `tzdata`).
- Runbook для власника `docs/deploy/hetzner.md` (українською), розділ деплою в `DESIGN.md`, команди в `CLAUDE.md`.
- Нових залежностей і змінних середовища немає.

## Що зроблено

- `Dockerfile`, `.dockerignore`, `deploy/docker/compose.yaml`, `deploy/docker/serve.json`, `deploy/tailscale-policy-snippet.hujson` — підхід і закріплені версії перенесено з `garmin-mcp` (`origin/main`, з блоком `logging` з його PR #4), назви, UID і теки — свої. Код garmin-mcp не імпортується (D3).
- `tests/test_deploy.py` (15): розбір файлів як тексту, без YAML-парсера; назви змінних і значення — з констант коду (`db.DB_ENV`, `remote.*`, `usda.KEY_ENV`, `dates.KYIV`) — склад сервісів, `TZ`, база під `/data`, секретів у compose немає, однаковий `logging` в обох сервісах, ні `ports:`/`expose:`/`network_mode`/`external:`, `mem_limit`/`pids_limit`/`restart`/`no-new-privileges` в обох, `hostname` сайдкара ≠ жодній назві сервісу, user 10002 і `read_only`, bind теки з `create_host_path: false`, `serve.json` (проксі на сервіс compose і його порт, не на сайдкар; ключі `AllowFunnel` = ключі `Web`), `ARG APP_UID`/`APP_GID` у `Dockerfile` = `user:` у compose, `ENTRYPOINT`, HEALTHCHECK на `remote.HEALTH_PATH`, контекст збирання за `.dockerignore`.
- `docs/deploy/hetzner.md` — runbook: правила, крок 0 з порогами (менше 5 ГБ на `/` або менше 700 МБ `available` — стоп), політика й ключ Tailscale, клон, файли змінних, тека даних, запуск, конектор, перевірки, оновлення, ротація, діагностика, відкат, «після деплою».
- `docs/DESIGN.md` — підрозділ «Контейнери (B2)»; `CLAUDE.md` — команди `--http`, `calories-mcp-token`, `docker compose` (лише на VPS) і рядок про runbook.

## Часові пояси в образі

`python:3.12.16-slim-trixie` уже містить Debian-пакет `tzdata` (`2026f-0+deb13u1`, `/usr/share/zoneinfo/Europe/Kyiv` є), тож `ZoneInfo("Europe/Kyiv")` працює без змін. Ризик із беклогу не справдився: ні системний пакет у Dockerfile, ні залежність PyPI `tzdata` не потрібні, питання власнику не виникло.

## Перевірки (локально, Mac, Docker 29.10.1, 13.12.2026)

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| `docker build` | успішно | успішно (з кешем ~4 с); образ 261 МБ (261 275 208 байт), arm64 | так |
| `ZoneInfo("Europe/Kyiv")` в образі | працює | `ok Europe/Kyiv`; PyPI `tzdata` немає, системний `tzdata` 2026f | так |
| `dates.today()` з `TZ=Europe/Kyiv` (і без `TZ`) | київська дата | `2026-12-13` = `TZ=Europe/Kyiv date +%F` (без `TZ` теж `2026-12-13`: код рахує в `Europe/Kyiv` сам) | так |
| `docker run --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true --user 10002:10002 -v <scratch>:/data`, токен 43 символи (згенеровано в shell, не виводився), `-p 127.0.0.1:<вільний порт>:8000` лише для тесту | контейнер стартує, стає `healthy` | `healthy` | так |
| `GET /health` | 200 | 200, `{"status":"ok"}` | так |
| `POST /mcp` без токена | 401 | 401 | так |
| `tools/list` з токеном | 11 інструментів | 11: `find_food`, `save_food`, `update_food`, `find_recipe`, `save_recipe`, `update_recipe`, `log`, `edit_entry`, `delete_entry`, `get_day`, `get_week` | так |
| `tools/call get_day` | відповідь з бази, київська дата | `isError: false`, `date: 2026-12-13`, `entries: []` | так |
| База і WAL у змонтованій теці | `calories.db` + `-wal`/`-shm` | після запиту — `calories.db` (SQLite прибирає `-wal`/`-shm`, коли закривається останнє з'єднання); `PRAGMA journal_mode` = `wal`, байти 18–19 заголовка = 2/2 (WAL); при відкритому з'єднанні в теці `calories.db`, `calories.db-shm`, `calories.db-wal` | так |
| `id` у контейнері | 10002 | `uid=10002(calories) gid=10002(calories)` | так |
| Запис поза `/data` і `/tmp` | помилка | `/app/x`, `/x`, `/etc/x` → `Read-only file system`; `/tmp` і `/data` — запис працює | так |
| Токен у логах контейнера | немає | 0 збігів токена, 0 `authorization`, 0 traceback (12 рядків) | так |
| Тестовий контейнер прибрано | — | `docker stop` + `docker rm calories-b2-test` | — |
| `docker compose config` (копія `compose.yaml` у scratch, `env_file` → порожні тимчасові файли, bind → scratch-тека; нічого в `/etc` не створювалось) | валідний | `config --quiet` — OK; в обох `max-file: "3"`, `max-size: 10m`, `mem_limit` 256 МБ, жодного `ports`/`published` | так |
| Запуск копії Compose (проєкт `calories-b2-test`, обидва сервіси, `tailscale` без ключа — чекає входу) | `calories-mcp` `healthy`, нічого не опубліковано | обидва `Up`, `calories-mcp` `(healthy)`, PORTS порожньо, `PortBindings` = `{}` | так |
| `getent hosts calories-mcp` з контейнера `tailscale` (пастка 502) | IP контейнера `calories-mcp`, не свій | `172.22.0.2 calories-mcp`; свій — `172.22.0.3 ts-calories-mcp` | так |
| З `tailscale`: `http://calories-mcp:8000/health`, `POST /mcp` | 200; 401 | `{"status":"ok"}`; `401 Unauthorized` | так |
| `docker inspect` обох контейнерів Compose | `unless-stopped`, `{json-file map[max-file:3 max-size:10m]}`, 256 МБ | так, для обох | так |
| Прибирання | — | `down -v` (мережа і volume `calories-b2-test_*`), видалено образи `calories-b2-test:local` і `tailscale/tailscale:v1.106.4` (стягнутий для тесту); тимчасові файли з токеном видалено | — |
| Мутації файлів деплою (scratch-копії): `hostname: calories-mcp`, додано `ports:`, без `max-file`, `TZ: UTC`, `create_host_path: true`, bind файла бази, `USER root`, без `*.db` у `.dockerignore`, проксі на `ts-calories-mcp` | кожна — падіння `tests/test_deploy.py` | 9 з 9: по 1 failed | так |
| `uv run pytest` | усе зелене | 457 passed (було 437, +20 у `test_deploy.py`) | так |
| `uv run ruff check .`, `uv run ruff format --check .` | чисто | чисто | так |

### Чистка без зміни поведінки (13.12.2026)

`.dockerignore` → список дозволеного; `ARG APP_UID=10002`/`APP_GID` у `Dockerfile` (10002 записано в ньому один раз; `user: "10002:10002"` у compose лишається навмисно, як у garmin-mcp); у compose прибрано `driver: bridge` (типовий драйвер), мережа `calories-mcp` лишилася; кожне «чому» в коментарях — один раз, деінде посилання; тести — на константах коду, з одним розбором `environment:`.

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| `uv run pytest` | усе зелене | 452 passed (`test_deploy.py`: 20 → 15, параметризований тест `.dockerignore` на 6 випадків став одним) | так |
| `uv run ruff check .`, `uv run ruff format --check .` | чисто | чисто | так |
| Мутації: проксі `serve.json` на `:8001`, проксі на `ts-calories-mcp`, `ports:` у `calories-mcp`, без `!src`, без `**/*.db` у `.dockerignore` | кожна — падіння | 5 з 5: по 1 failed; файли відновлено, 15 passed | так |
| `docker build` з новим `.dockerignore` | успішно | успішно; у `/app/.venv/.../site-packages/calories_mcp` є пакет і обидві міграції; `Config.User` = `10002:10002`, `ENV` як раніше | так |
| Вміст контексту (`COPY . /ctx` у тимчасовому образі) | лише дозволене | `LICENSE`, `README.md`, `pyproject.toml`, `uv.lock`, 15 `.py` і 2 `.sql` у `src`; `__pycache__` немає | так |
| `ZoneInfo('Europe/Kyiv')` та `import calories_mcp.remote` в образі; `id` | `ok`; uid 10002 | `ok`; `uid=10002(calories) gid=10002(calories)` | так |
| `docker compose config` (scratch-копія, порожні `env_file`) до і після | однаково | `config --quiet` OK; різниця лише в рядку `driver: bridge` у мережі | так |
| `CALORIES_MCP_PORT: 8000` без лапок | Compose приймає | `config --quiet` OK, у результаті `"8000"`; лапки лишено для читабельності, тест перевіряє значення, а не лапки | так |
| Тимчасові образи | прибрано | `calories-b2-test:local`, `calories-b2-ctx:local` видалено | — |

Не перевірялося локально: вхід вузла в tailnet і сам Funnel (немає ключа Tailscale), запити до Open Food Facts і USDA з IP Hetzner, доступ хоста до IP контейнера (Docker Desktop тримає bridge у віртуальній машині), збирання під x86.

## Рев'ю

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | 1, `high` | Перевірка кроку 8 runbook передавала токен аргументом curl (`-H "Authorization: Bearer $T"`): поки curl працює, його видно в `ps` — це порушує правило 4 самого runbook (секрети не в аргументах команд). Тепер заголовок іде через stdin: `printf 'Authorization: Bearer %s\n' "$T" \| curl … -H @-` (printf — вбудована команда zsh, тож токена немає в аргументах жодного процесу); `read -s T` і `unset T` лишились. `-H @file` / `@-` є в curl з 7.55.0, на Mac — curl 8.7.1; локальна перевірка з фіктивним значенням проти слухача на 127.0.0.1: сервер отримав саме `Authorization: Bearer <значення>`, `Content-Type` і тіло | `test_the_runbook_never_puts_the_token_in_command_arguments` (шукає `-H` / `--header` з `Authorization: Bearer $`); на старому runbook упав на рядку 202 | виправлено |
| — | 2, `medium` | Нових зауважень немає (лише дрібниці нижче порогу) | — | чисто |

## Що лишається власнику

1. Кроки 0–6 runbook [`docs/deploy/hetzner.md`](../deploy/hetzner.md): перевірки місця й пам'яті, політика й ключ Tailscale, клон, `/etc/calories-mcp/{env,tailscale.env}`, `/var/lib/calories-mcp`, `up -d --build`.
2. Конектор у claude.ai (крок 7) і перевірки кроку 8, зокрема перший живий тест OFF і USDA з IP Hetzner.
3. **Перевірка з телефона:** `get_day` через конектор у застосунку Claude — після неї B2 закривається (переноситься в `backlog-closed.md`).
4. За бажанням — PR у репозиторій realbaza (`docs/HOSTING.md`, копія політики), лише на прохання власника.
5. B3 (щоденний бекап бази) — окрема задача.

## Живий деплой (13.12.2026, власник)

| Перевірка | Очікувано | Фактично | Збіг |
| --- | --- | --- | --- |
| Місце й пам'ять до запуску | ≥5 ГБ на `/`, `available` ≥700 МБ | 33 ГБ, 2373 МБ | так |
| OFF і USDA з сервера (`curl` кореня) | будь-який HTTP-код | 200 і 302 | так |
| `up -d --build` | обидва `Up`, `calories-mcp` `healthy`, PORTS порожньо | так (збирання 9 с) | так |
| Вхід вузла | `calories-mcp` з `tag:calories-mcp` | `active login: calories-mcp.<tailnet>.ts.net`, `tags=tag:calories-mcp` | так |
| `funnel status` | `Funnel on` → `proxy http://calories-mcp:8000` | так | так |
| Конектор у claude.ai | підключається з токеном | `POST /mcp` 200 з адреси сайдкара | так |
| `get_day` з телефона | щоденник | працює, дані про їжу є | так |
| `find_food` з OFF і USDA з IP сервера | результати обох джерел | не перевірено | — |
| Крок 9 (`ss`, політика перезапуску, ліміт логів, сусіди) | порожньо; `unless-stopped`; 10m×3; 200 | не перевірено | — |
