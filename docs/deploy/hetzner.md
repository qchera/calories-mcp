# Етап B: сервер на VPS Hetzner (`realbaza`) у Docker Compose

Runbook для задач B2 і B3 ([`docs/journal/backlog-closed.md`](../journal/backlog-closed.md)) за рішеннями D4 і D15 ([`docs/DECISIONS.md`](../DECISIONS.md)): `calories-mcp --http` працює в Docker на наявному VPS Hetzner (`realbaza`, Ubuntu 24.04, x86) поряд із продом сайту РеалБази і garmin-mcp. Назовні сервер виводить **окремий вузол Tailscale** `calories-mcp` через Tailscale Funnel (публічний HTTPS від Tailscale). Підхід той самий, що в garmin-mcp (його `docs/deploy/hetzner.md`), з власними назвами, UID і теками.

Образ і Compose зібрано й перевірено локально на Mac 13.12.2026 (див. «Що перевірено локально»). Живий деплой на сервері ще не робився; чого не вдалося перевірити — позначено **«не перевірено»**.

**Усі кроки на сервері, в адмінці Tailscale і в claude.ai виконує власник.** Агент по SSH не ходить: він готує файли в репозиторії й команди, які власник копіює.

## Головні правила

1. **Сайт і garmin-mcp не чіпаємо.** Не можна змінювати:
   - теки `/opt/realbaza/*`, `/etc/realbaza/*` і все, що належить garmin-mcp (`/opt/garmin-mcp`, `/etc/garmin-mcp`, `/var/lib/garmin-mcp`);
   - Docker-мережу `realbaza-web`, сервіс `cloudflared`, таймер `realbaza-update`;
   - вузол Tailscale `realbaza` і його тег `tag:realbaza`, а також записи `tag:garmin-mcp`.
2. **Заборонені команди:** `systemctl restart docker` і ручний ребут (зупинять сайт), `docker system prune -a` (видалить невикористані образи сайту, якими відкочуються його оновлення), `docker volume prune` (видалить стан вузлів Tailscale — їх доведеться заново авторизувати).
3. **Жодних `ports:` у `compose.yaml`.** Docker обходить ufw (фаєрвол Ubuntu) для опублікованих портів, тож будь-який `ports:` відкриває порт в інтернет. Назовні — лише Funnel. Це перевіряє тест `tests/test_deploy.py`.
4. **Секрети** (`CALORIES_MCP_TOKEN`, `USDA_FDC_API_KEY`, ключ Tailscale) — не в чат, не в git, не в аргументи команд, не на скриншоти. Вводяться лише в `nano` на сервері або через `read -s`.

## Як це влаштовано

```
claude.ai (сервери Anthropic) ──HTTPS──▶ Funnel ▶ вузол tailnet «calories-mcp» (контейнер tailscale)
                                                      │ http://calories-mcp:8000
                                                      │ мережа Compose «calories-mcp» (bridge, без ports:)
                                                      ▼
                                       контейнер calories-mcp, 0.0.0.0:8000 у власному контейнері
                                       (/mcp, /health) ──▶ інтернет: Open Food Facts, USDA
                                                      │
                                                      ▼
                                       /data (bind з /var/lib/calories-mcp): calories.db, -wal, -shm
```

- [`deploy/docker/compose.yaml`](../../deploy/docker/compose.yaml) — проєкт Compose `calories-mcp`, власна bridge-мережа `calories-mcp`, два сервіси:
  - `tailscale` — сайдкар (допоміжний контейнер поруч з основним): офіційний образ `tailscale/tailscale` у режимі userspace (без `/dev/net/tun` і `NET_ADMIN`), стан — у named volume `calories-mcp_tailscale-state`. Docker-`hostname` — `ts-calories-mcp`, а не `calories-mcp`: Docker прописує власне ім'я контейнера в його `/etc/hosts`, і `http://calories-mcp:8000` вело б сайдкар сам на себе (502, garmin-mcp на цьому вже спіткнувся). Ім'я вузла в tailnet задає `TS_HOSTNAME=calories-mcp`, тег — `tag:calories-mcp`.
  - `calories-mcp` — образ із [`Dockerfile`](../../Dockerfile): користувач `10002` (у garmin-mcp — `10001`, щоб процеси двох проєктів не мали доступу до файлів одне одного), файлова система лише для читання, `tmpfs /tmp`, без capabilities, `no-new-privileges`, Docker HEALTHCHECK опитує `/health`.
  - писати можна лише в `/data` — це **тека** `/var/lib/calories-mcp` хоста, а не файл бази: SQLite у режимі WAL кладе поряд з `calories.db` файли `calories.db-wal` і `calories.db-shm`. `create_host_path: false` — Docker теку сам не створює (вона була б від root, і сервер не зміг би писати).
  - обидва: `mem_limit: 256m`, `pids_limit`, `restart: unless-stopped`, логи обмежено 3 файлами × 10 МБ (≈30 МБ на контейнер).
  - з етапу C є третій сервіс, `bot` — Telegram-бот `calories-mcp-bot` (D16): той самий образ, лише читає ту саму базу, власна мережа `calories-mcp-bot`, без портів. Розділ 12.
- [`deploy/docker/serve.json`](../../deploy/docker/serve.json) — Serve/Funnel: HTTPS на 443 → `http://calories-mcp:8000`, `AllowFunnel` увімкнено; `${TS_CERT_DOMAIN}` контейнер підставляє сам.
- [`deploy/tailscale-policy-snippet.hujson`](../../deploy/tailscale-policy-snippet.hujson) — Funnel дозволено лише `tag:calories-mcp`.
- Мережа не `internal`, бо серверу потрібні Open Food Facts і USDA; вихідний доступ не відкриває вхідного. До `<IP контейнера>:8000` дістаються лише сам хост (через bridge; `/mcp` однаково вимагає токен) і сайдкар; інші мережі Docker (`realbaza-web`, `garmin-mcp`) — ні, публічний IP — ні.

Адреса конектора: `https://calories-mcp.<tailnet>.ts.net/mcp`.

У таблицях і командах нижче `…` означає `sudo docker compose -f deploy/docker/compose.yaml`, виконується в `/opt/calories-mcp`. `deploy` не в групі `docker` (членство в ній дорівнює root), тож усе `docker` — через `sudo`.

## 0. Місце, пам'ять, мережа — до всього іншого

```bash
ssh deploy@realbaza
df -h /                                   # вільне місце на корені
sudo docker system df                     # образи / контейнери / volumes / build cache
free -m                                   # пам'ять: стовпець available
sudo docker stats --no-stream             # скільки займають сайт і garmin-mcp
sudo journalctl --disk-usage              # розмір системних журналів
sudo docker compose version               # потрібен Compose v2.24 або новіший (розділ 12.0)
curl -sS -o /dev/null -w '%{http_code}\n' https://world.openfoodfacts.org/   # будь-який HTTP-код = з'єднання є
curl -sS -o /dev/null -w '%{http_code}\n' https://api.nal.usda.gov/          # так само
```

**Зупинитися й нічого не запускати**, якщо:

- на `/` вільно **менше 5 ГБ** (образ calories-mcp — 261 МБ на Mac, плюс build cache першого збирання і образ `tailscale/tailscale`);
- у `free -m` `available` **менше 700 МБ** (два контейнери до 256 МБ кожен).

Місце не звільняти за рахунок сайту.

## 1. Адмінка Tailscale: політика і ключ

### 1.1. DNS

Admin console → **DNS**: мають бути ввімкнені **MagicDNS** і **HTTPS Certificates** (для garmin-mcp уже ввімкнено). Назви вузлів потрапляють у публічний журнал сертифікатів (Certificate Transparency); `calories-mcp` нічого особистого не містить.

### 1.2. Політика tailnet

Admin console → **Access controls**. Відкрийте [`deploy/tailscale-policy-snippet.hujson`](../../deploy/tailscale-policy-snippet.hujson) і **допишіть** його записи в наявні розділи:

- у `tagOwners` — `"tag:calories-mcp": ["autogroup:admin"]`;
- у `nodeAttrs` — `{"target": ["tag:calories-mcp"], "attr": ["funnel"]}`.

Записи для `tag:realbaza` і `tag:garmin-mcp` не змінюйте; в `grants`/`acls` нічого не додавайте (вузол із тегом без правил нікуди не має доступу). Збережіть.

### 1.3. Ключ авторизації (auth key)

Admin console → **Settings → Keys → Generate auth key**:

| Поле | Значення | Чому |
|---|---|---|
| Description | `calories-mcp docker` | |
| Reusable | **вимкнено** | ключ потрібен один раз — для першого входу контейнера |
| Expiration | 1 день | після першого входу ключ більше не потрібен |
| Ephemeral | **вимкнено** | ефемерний вузол зникає, щойно відключився, — після нічного ребуту адреса зникла б |
| Pre-approved | **увімкнено** | вузол не чекатиме ручного схвалення, якщо ввімкнено device approval |
| Tags | `tag:calories-mcp` | тег з'являється тут після кроку 1.2 |

Ключ (`tskey-auth-…`) знадобиться лише в кроці 3. Для вузла з тегом key expiry типово вимкнено.

## 2. Код на сервері

Репозиторій публічний (D8), тож звичайний https-клон без ключів:

```bash
sudo install -d -o deploy -g deploy -m 755 /opt/calories-mcp
git clone https://github.com/qchera/calories-mcp /opt/calories-mcp
cd /opt/calories-mcp && git log --oneline -1
```

## 3. Файли змінних (`root`, тека 700, файли 600)

`env_file` читає не демон Docker, а CLI `docker compose`, запущений під `sudo`, тобто root. Значення вводите в `nano`: вони не потрапляють ні в shell history, ні в чат.

З Mac — тека і ключ Tailscale:

```bash
ssh -t deploy@realbaza 'sudo install -d -o root -g root -m 700 /etc/calories-mcp && sudo install -m 600 -o root -g root /dev/null /etc/calories-mcp/tailscale.env && sudo nano /etc/calories-mcp/tailscale.env'
```

Вміст:

```ini
TS_AUTHKEY=<ключ з кроку 1.3>
```

Змінні сервера:

```bash
ssh -t deploy@realbaza 'sudo install -m 600 -o root -g root /dev/null /etc/calories-mcp/env && sudo nano /etc/calories-mcp/env'
```

Вміст (токен — з кроку 4, ключ USDA — той, що власник зареєстрував на api.data.gov, D11):

```ini
CALORIES_MCP_TOKEN=<токен з менеджера паролів>
USDA_FDC_API_KEY=<ключ api.data.gov>
```

`CALORIES_MCP_DB`, `CALORIES_MCP_HOST`, `CALORIES_MCP_PORT` і `TZ` задані в `compose.yaml` — у цей файл їх не пишіть. Без `USDA_FDC_API_KEY` сервер працює, але `find_food` шукає лише в бібліотеці й Open Food Facts і пише про це в `note`.

Перевірка (лише назви, без значень):

```bash
sudo ls -la /etc/calories-mcp                   # drwx------ root root .; -rw------- root root env, tailscale.env
sudo sed 's/=.*/=…/' /etc/calories-mcp/env /etc/calories-mcp/tailscale.env
```

## 4. Токен доступу (на Mac)

```bash
cd ~/PycharmProjects/calories-mcp && uv run calories-mcp-token
```

43 символи. Збережіть у менеджер паролів (запис «calories-mcp bearer token») і вставте в `/etc/calories-mcp/env` у кроці 3. Токен новий, не той, що в garmin-mcp (D12).

## 5. Тека даних

```bash
sudo install -d -o 10002 -g 10002 -m 700 /var/lib/calories-mcp
sudo ls -ld /var/lib/calories-mcp               # drwx------ 10002 10002
```

Створити **до** запуску: `compose.yaml` не дає Docker створити її самому. База `calories.db` з'явиться тут під час першого запиту до інструмента. Щоденні копії лягають у підтеку `backups` — розділ 10.

## 6. Запуск

```bash
cd /opt/calories-mcp
… up -d --build
… ps                    # calories-mcp: (healthy) за ~15–30 с, обидва Up, PORTS порожньо
… logs --tail=50
```

Перше збирання на сервері — кілька хвилин (тягне `python:3.12-slim` і залежності). У логах `tailscale` — вхід і застосування serve-конфігурації; у логах `calories-mcp` — `Uvicorn running on http://0.0.0.0:8000` (адреса всередині контейнера, не хоста).

Після першого успішного входу рядок `TS_AUTHKEY` можна прибрати (`sudo nano /etc/calories-mcp/tailscale.env`): стан вузла лежить у volume, а `TS_AUTH_ONCE=true` не логіниться повторно.

В адмінці Tailscale (Machines) має з'явитися `calories-mcp` з тегом `tag:calories-mcp`, без «Expires».

## 7. Конектор у claude.ai

claude.ai → **Customize → Connectors → Add custom connector**:

- Server URL: `https://calories-mcp.<tailnet>.ts.net/mcp`, Name: `Calories`;
- Sign-in method: **API key**;
- поле API key: лише токен, **без** слова `Bearer`;
- **Send as: Authorization: Bearer**;
- додаткових заголовків не треба.

«No sign-in» + власний заголовок `Authorization` claude.ai відхиляє (перевірено на garmin-mcp 12.12.2026). Конектор акаунта працює у вебі, мобільному застосунку і Claude Desktop.

## 8. Перевірки

З Mac. Mac у tailnet, тож звичайний `curl https://calories-mcp.<tailnet>.ts.net/...` дає `000`: MagicDNS веде на tailnet-IP вузла, а доступу до `tag:calories-mcp` в учасників свідомо немає. Тому — через публічний IP Funnel (`--resolve`). Команди для zsh (`R` — масив):

```bash
H=calories-mcp.<tailnet>.ts.net; URL=https://$H
IP=$(dig +short $H @1.1.1.1 | head -1); R=(--resolve $H:443:$IP)
curl -s -w ' %{http_code}\n' "$URL/health" $R                      # {"status":"ok"} 200
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$URL/mcp" $R     # 401

read -s T            # окремою командою: вставте токен, Enter; на екрані нічого не з'явиться
echo ${#T}           # 43
# Заголовок з токеном іде в curl через stdin (`-H @-`), а не аргументом: аргументи curl видно в `ps`, поки він працює (правило 4); printf — вбудована команда zsh, тож токена немає в аргументах жодного процесу.
printf 'Authorization: Bearer %s\n' "$T" | curl -s -X POST "$URL/mcp" $R \
  -H @- \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2025-06-18' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' \
  | python3 -c 'import sys, json; t = json.load(sys.stdin)["result"]["tools"]; print(len(t), [x["name"] for x in t])'
unset T                                                             # 11 інструментів
```

| Перевірка | Як | Очікувано |
|---|---|---|
| Health | `curl "$URL/health" $R` | 200, `{"status":"ok"}` |
| Без токена | `POST /mcp` без заголовка | 401 |
| Інструменти | `tools/list` вище | 11: `find_food`, `save_food`, `update_food`, `find_recipe`, `save_recipe`, `update_recipe`, `log`, `edit_entry`, `delete_entry`, `get_day`, `get_week` |
| Реальні дані | у Claude: «що я сьогодні їв» (`get_day`) | відповідь із бази на сервері (спершу порожній день), дата — київська |
| Open Food Facts і USDA з IP Hetzner (перший живий тест) | у Claude: «знайди гранолу Axa» (`find_food`; зовнішні джерела запитуються, лише коли в бібліотеці нічого не знайдено — на свіжій базі так і є) | є `off_results` і `usda_results`; у `note` немає збою джерела чи «USDA не налаштовано». Чи не блокують OFF і USDA IP дата-центру — **не перевірено** до цього кроку |
| З телефона без Tailscale | `/health` з мобільного інтернету; потім `get_day` через конектор у застосунку Claude | 200; щоденник (це і є «готово» для B2) |
| Нічого не опубліковано | на сервері `sudo ss -ltn 'sport = :8000'`; стовпець PORTS у `… ps` | порожньо |
| Публічний IP закритий | з Mac `nc -vz -w 5 <публічний-IP> 8000` | timeout / refused |
| Політика перезапуску | `sudo docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' $(… ps -q)`; `systemctl is-enabled docker` | обидва `unless-stopped`; `enabled` |
| Ліміт логів | `sudo docker inspect -f '{{.Name}} {{.HostConfig.LogConfig}}' $(… ps -q)` | для обох `{json-file map[max-file:3 max-size:10m]}` |
| Тека даних | `sudo ls -la /var/lib/calories-mcp` після першого запиту | `calories.db` від `10002`; під час роботи поряд `-wal` і `-shm` |
| Сусіди живі | `curl -sI https://realbaza.com.ua \| head -1`; `/health` garmin-mcp (так само з `--resolve`) | як і раніше: 200 / 200 |
| Оновлення сайту | `systemctl list-timers realbaza-update.timer` | таймер іде |
| Логи чисті | `… logs --tail=100` | без tracebacks; ні токена, ні `Authorization`, ні ключа USDA, ні вмісту щоденника |
| Ребут | **не робити вручну.** Після нічного автоматичного ребуту (unattended-upgrades) — `uptime -s` і `/health` | знову 200 |

Сканери почнуть стукати за секунди після видачі сертифіката (`/.env`, `/wp-admin` → 401): ім'я вузла вони беруть із журналів Certificate Transparency. Це очікувано. Лише справжній трафік:

```bash
… logs --since 1h calories-mcp | grep -vE '" 401$'
```

## 9. Обслуговування

### Оновлення коду

```bash
cd /opt/calories-mcp && git pull --ff-only
… up -d --build
sudo docker image prune -f                          # лише dangling-образи (без тегу), образи сайту не зачіпає
sudo docker builder prune -f --filter until=168h    # build cache, старший за тиждень
```

Жодних `docker system prune -a` і `docker volume prune` (див. «Головні правила»). Бекапів ці команди не зачіпають: копії — звичайні файли в `/var/lib/calories-mcp/backups`, а не образ чи volume. Якщо в PR змінилися `deploy/systemd/*`, після `git pull` ще раз виконайте `install` і `daemon-reload` з розділу 10.1: у `/etc/systemd/system` лежать копії, а не посилання. Оновлення образу Tailscale — новий тег `tailscale/tailscale:v…` у `compose.yaml` через PR, потім те саме `up -d`; стан вузла лишається у volume.

### Ротація токена доступу

1. На Mac: `uv run calories-mcp-token` → менеджер паролів.
2. На сервері: `sudo nano /etc/calories-mcp/env` → новий `CALORIES_MCP_TOKEN`; `… up -d --force-recreate calories-mcp` (`env_file` читається лише під час створення контейнера, `restart` його не перечитає).
3. Оновіть API key у конекторі (не редагується — видаліть і додайте заново).
4. Старий токен → 401, новий → 200.

Так само для `USDA_FDC_API_KEY`.

### Діагностика

| Симптом | Що робити |
|---|---|
| `/health` ззовні не відповідає | `… ps`, `… logs tailscale`; вузол online у Machines?; `… exec tailscale tailscale funnel status` |
| Funnel відповідає 502 | `… ps` (`calories-mcp` `healthy`?); `… exec tailscale getent hosts calories-mcp` має дати IP контейнера `calories-mcp`, а не самого `tailscale` (інакше в `tailscale` знову `hostname: calories-mcp`) |
| `000` з Mac у tailnet | Очікувано: перевіряйте з `--resolve` (крок 8) або з пристрою поза tailnet |
| 401 | Немає заголовка або токен інший; у конекторі — API key без `Bearer`, Send as `Authorization: Bearer` |
| `calories-mcp` перезапускається з кодом 2 | `CALORIES_MCP_TOKEN` відсутній, коротший за 32 символи чи з недрукованими символами — `… logs calories-mcp` (значення там не буде) |
| `unable to open database file` / `Permission denied` | `sudo chown 10002:10002 /var/lib/calories-mcp && sudo chmod 700 /var/lib/calories-mcp` |
| `up` падає: bind source path does not exist | Не створено `/var/lib/calories-mcp` — крок 5 |
| `note` у `find_food` про збій OFF або USDA | Тимчасово (503, ліміт OFF 10 пошуків/хв) — повторити пізніше; постійно з сервера — можливо, IP дата-центру блокують: сказати агенту |
| Вузол просить авторизацію знову | Зник volume `calories-mcp_tailscale-state`: новий ключ (крок 1.3) у `tailscale.env`, `up -d`; старий вузол видалити в адмінці |

## 10. Бекап (B3)

Рішення D15: раз на добу systemd-таймер запускає одноразовий контейнер із тим самим образом (`docker compose run --rm`), і `calories-mcp-backup` копіює базу через backup API SQLite у `/var/lib/calories-mcp/backups` (у контейнері — `/data/backups`). Лежать 14 останніх щоденних копій `calories-YYYY-MM-DD.db` (дата — київська), старші видаляються; інших файлів у теці скрипт не чіпає. Пакет `sqlite3` на сервер не потрібен.

- [`deploy/systemd/calories-mcp-backup.service`](../../deploy/systemd/calories-mcp-backup.service) — `Type=oneshot`, від root (`deploy` не в групі `docker`): `docker compose -f /opt/calories-mcp/deploy/docker/compose.yaml run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp`. Контейнер успадковує налаштування сервісу `calories-mcp` (`read_only`, `user 10002`, `cap_drop: ALL`, bind `/data`), `--no-deps` не чіпає ні сервер, ні `tailscale`, нічого не слухає. `env_file` сервісу Compose передає й сюди (так влаштований `run`), але скрипт змінних з токеном не читає й не логує.
- [`deploy/systemd/calories-mcp-backup.timer`](../../deploy/systemd/calories-mcp-backup.timer) — `OnCalendar=*-*-* 03:30:00 Europe/Kyiv` (03:30 за Києвом незалежно від часового поясу сервера; взимку це 01:30 UTC, влітку 00:30 UTC), `RandomizedDelaySec=10min`, `Persistent=true` (пропущений через вимкнений сервер запуск відбудеться одразу після старту).
- Копія — узгоджений знімок останнього закомітованого стану, навіть коли сервер саме пише; файл самодостатній (журнал `DELETE`, `-wal` не потрібен), перевірений `PRAGMA integrity_check`; тека 700, файли 600, власник 10002. Повторний запуск того ж дня замінює файл цього дня. Саму базу скрипт відкриває лише для читання й не мігрує.

### 10.1. Встановити таймер (один раз)

```bash
cd /opt/calories-mcp && git pull --ff-only
… up -d --build                                     # новий образ зі скриптом calories-mcp-backup; сервер перестворюється (кілька секунд)
… ps                                                # calories-mcp: (healthy)
… run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp --help   # usage: calories-mcp-backup [-h] [--dir DIR] [--keep KEEP]
command -v docker                                   # /usr/bin/docker — шлях з ExecStart
sudo install -m 644 deploy/systemd/calories-mcp-backup.service deploy/systemd/calories-mcp-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now calories-mcp-backup.timer
systemctl list-timers calories-mcp-backup.timer     # NEXT — найближчі 03:30–03:40 за Києвом
```

`up -d --build` тут обов'язковий: сервер, розгорнутий до B3, працює зі старим образом `calories-mcp:local`, у якому скрипта ще немає, а таймер запускає саме цей образ — без перезбирання кожен запуск падав би з `executable file not found`. `--help` перевіряє, що скрипт в образі є, ще до таймера; якщо замість usage — `executable file not found`, образ не перезібрався: повторіть `… up -d --build` і подивіться його вивід.

Перший запуск вручну, не чекаючи ночі (`start` для `oneshot` чекає, поки копія не буде готова):

```bash
sudo systemctl start calories-mcp-backup.service
journalctl -u calories-mcp-backup.service -n 20     # calories-mcp-backup: wrote calories-YYYY-MM-DD.db (… bytes) in /data/backups; removed 0 old backup(s)
sudo ls -la /var/lib/calories-mcp/backups           # drwx------ 10002 10002 .; -rw------- 10002 10002 calories-YYYY-MM-DD.db
```

| Перевірка | Як | Очікувано |
|---|---|---|
| Таймер увімкнено | `systemctl is-enabled calories-mcp-backup.timer`; `systemctl list-timers calories-mcp-backup.timer` | `enabled`; є NEXT |
| Копія зроблена | `journalctl` вище | рядок `wrote … removed …`, код виходу 0 (`systemctl status calories-mcp-backup.service` → `status=0/SUCCESS`) |
| Сервер не зачеплено | `… ps` | `calories-mcp` `Up (healthy)`, як і до бекапу; одноразового контейнера `…-run-…` немає |
| Логи без даних | `journalctl -u calories-mcp-backup.service` | лише назва файлу, розмір, кількість видалених; ні токена, ні назв продуктів |

Поряд з `calories.db` після бекапу можуть лишитися порожні `calories.db-wal` і `calories.db-shm`, якщо їх не було: з'єднання лише для читання їх створює, але не видаляє. Це нормально, сервер їх використає.

Розмір: 14 копій бази; база мала (на старті — 64 КБ). Місце на `/` перевіряйте, як у кроці 0.

### 10.2. Забрати копії на Mac (вручну, коли захочете)

Фонового агента на Mac немає (D15). Копії належать `10002` і лежать у теці 700, тож `deploy` прочитати їх напряму не може — читає `sudo tar` на сервері, а розпаковує `tar` на Mac:

```bash
mkdir -p -m 700 ~/Backups/calories-mcp          # поза будь-яким репозиторієм
ssh deploy@realbaza 'sudo tar -C /var/lib/calories-mcp/backups -cf - .' | tar -xf - -C ~/Backups/calories-mcp
ls -la ~/Backups/calories-mcp                   # calories-YYYY-MM-DD.db, права 600
```

Команда працює, лише якщо `sudo` на сервері не питає пароль: без терміналу (`ssh -t` тут не можна — він зіпсує потік `tar`) запит пароля не з'явиться. Перевірка: `ssh deploy@realbaza sudo -n true && echo ok`. Для `deploy` так налаштовано: перевірено 14.12.2026 — `sudo -n docker compose … run` і `sudo tar` з Mac пройшли без пароля. На Mac старі копії не видаляються самі — прибирайте вручну, коли захочете. Копії — особисті дані: не в git, не в спільні теки.

Перевірити копію на Mac (необов'язково): `sqlite3 ~/Backups/calories-mcp/calories-YYYY-MM-DD.db 'PRAGMA integrity_check'` → `ok`.

### 10.3. Відновлення з копії

1. Спершу збережіть поточний стан окремо (працює, поки сервер іде), у власну теку для кожного відновлення:

   ```bash
   cd /opt/calories-mcp
   … run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp --dir "/data/before-restore-$(date +%Y%m%d-%H%M%S)"
   ```

   `$(date …)` розгортає shell на сервері ще до `sudo`, тож скрипт отримує одну готову теку, наприклад `/data/before-restore-20261213-142501` (на хості — `/var/lib/calories-mcp/before-restore-…`; скрипт створює її з правами 700, файл у ній — 600). Окрема тека потрібна, бо повторний запуск того ж дня в ту саму теку замінив би файл дня — друге відновлення за день стерло б єдину копію стану до першого. Ротація дивиться лише в теку, передану в `--dir` (щоденний таймер — лише в `backups`), тож теки `before-restore-…` ніколи не видаляються самі. Це особисті дані: лежать, поки власник не прибере їх сам.

2. Виберіть копію: `sudo ls -la /var/lib/calories-mcp/backups`.
3. Зупиніть сервер, покладіть копію на місце бази, приберіть старі `-wal`/`-shm` (вони від старої бази й зіпсували б відновлену), запустіть:

   ```bash
   … stop calories-mcp
   sudo install -o 10002 -g 10002 -m 600 /var/lib/calories-mcp/backups/calories-YYYY-MM-DD.db /var/lib/calories-mcp/calories.db
   sudo rm -f /var/lib/calories-mcp/calories.db-wal /var/lib/calories-mcp/calories.db-shm
   … start calories-mcp
   … ps                                            # calories-mcp (healthy)
   ```

4. У Claude: «що я їв <дата>» (`get_day`) — записи на дату копії мають бути на місці.

Копія з Mac відновлюється так само, тільки спершу її треба покласти на сервер (`scp` у домашню теку `deploy`, потім `sudo install …` звідти й видалити файл із домашньої теки).

## 11. Відкат

```bash
cd /opt/calories-mcp && … down          # з -v — ще й стерти стан вузла Tailscale
```

Далі в адмінці Tailscale: Machines → `calories-mcp` → Remove; за бажанням — прибрати `tag:calories-mcp` і його `nodeAttrs` з політики. База в `/var/lib/calories-mcp` лишається: це особисті дані, їх не видаляти без окремого рішення власника.

Прибрати лише таймер бекапу: `sudo systemctl disable --now calories-mcp-backup.timer`, `sudo rm /etc/systemd/system/calories-mcp-backup.service /etc/systemd/system/calories-mcp-backup.timer`, `sudo systemctl daemon-reload`. Теку `/var/lib/calories-mcp/backups` і копії на Mac це не зачіпає: це теж особисті дані, вони не видаляються без рішення власника; `… down` (і з `-v`) їх не видаляє — це bind-тека, не volume. Сайт і garmin-mcp відкат не зачіпає: окремий проєкт Compose, окрема мережа, окремий вузол.

## 12. Telegram-бот (C2)

Рішення D6 і D16: бот `calories-mcp-bot` показує `/today` і `/week` таблицями й нічого не записує. Він сам опитує Telegram (long polling, `getUpdates`), тож вхідних з'єднань, портів і Funnel у нього немає — лише вихідні запити до `api.telegram.org`. Відповідає тільки на chat id власника — його приватного чату з ботом; повідомлення з інших чатів лишаються без відповіді.

- Сервіс `bot` у [`compose.yaml`](../../deploy/docker/compose.yaml): той самий образ `calories-mcp:local`, `entrypoint: ["calories-mcp-bot"]`, той самий захист, що в `calories-mcp` (`read_only`, `10002:10002`, `cap_drop: ALL`, `no-new-privileges`, логи 3 × 10 МБ, `TZ: Europe/Kyiv`, `unless-stopped`), власна bridge-мережа `calories-mcp-bot` — до сервера й сайдкара доступу немає. HEALTHCHECK образу вимкнено: він опитує `/health` сервера, а бот нічого не слухає; тож у `… ps` біля `bot` немає `(healthy)` — це очікувано.
- `/data` — той самий bind `/var/lib/calories-mcp`, доступний для запису: базу бот відкриває лише для читання (`mode=ro`), але SQLite у режимі WAL і такому з'єднанню потрібен файл `calories.db-shm` (без нього — створити). Сам файл бази бот не змінює.
- Секрети — окремий файл `/etc/calories-mcp/telegram.env` (`CALORIES_MCP_TELEGRAM_TOKEN`, `CALORIES_MCP_TELEGRAM_CHAT_ID`): токена бота немає в середовищі MCP-сервера, а bearer-токена й ключа USDA — у бота.
- Цей файл у `compose.yaml` необов'язковий (`env_file` з `required: false`, потрібен Compose ≥ 2.24): Compose читає `env_file` усіх сервісів проєкту перед будь-якою командою, тож обов'язковий файл, якого немає, зламав би й нічний бекап (`run --rm --no-deps … calories-mcp`, розділ 10), і `up` сервера. Без файлу ламається лише бот: він виходить з кодом 2 і називає відсутню змінну, Docker його перезапускає по колу (видно в `… logs bot` і `… ps`: `Restarting (2)`); сервер і бекапи працюють як раніше.

### 12.0. Версія Compose (на сервері)

```bash
sudo docker compose version                     # Docker Compose version v2.24.0 або новіша
```

Старіша за 2.24 не розуміє `path:`/`required:` у `env_file` і відмовиться читати `compose.yaml` — тоді спершу оновіть Compose тим способом, яким на сервер ставили Docker (з apt-репозиторію Docker це пакет `docker-compose-plugin`), а вже потім `git pull`.

### 12.1. Токен і chat id (на Mac)

1. Токен бота — від @BotFather (бот той самий, що в перевірці C1, або новий: `/newbot`). Збережіть у менеджер паролів (запис «calories-mcp telegram bot token»).
2. Chat id власника — додатне ціле число: id вашого приватного чату з ботом. Id групи чи каналу (від'ємний) бот не приймає (код 2): він перевіряє лише чат, тож у групі щоденник прочитав би кожен її учасник. Якщо його немає з C1: напишіть боту будь-що з телефона, потім на Mac (до запуску бота на сервері: поки він опитує, `getUpdates` відповідає 409):

```bash
read -s T            # окремою командою: вставте токен бота, Enter
# Токен у URL, тож URL іде в curl через stdin (`-K -`, конфіг curl), а не аргументом: аргументи видно в `ps` (правило 4).
printf 'url = "https://api.telegram.org/bot%s/getUpdates"\n' "$T" | curl -s -K - \
  | python3 -c 'import sys, json; print({u["message"]["chat"]["id"] for u in json.load(sys.stdin)["result"] if "message" in u})'
unset T              # {123456789} — це і є chat id
```

### 12.2. Файл змінних бота

```bash
ssh -t deploy@realbaza 'sudo install -m 600 -o root -g root /dev/null /etc/calories-mcp/telegram.env && sudo nano /etc/calories-mcp/telegram.env'
```

Вміст:

```ini
CALORIES_MCP_TELEGRAM_TOKEN=<токен бота з менеджера паролів>
CALORIES_MCP_TELEGRAM_CHAT_ID=<chat id з 12.1>
```

`CALORIES_MCP_DB` і `TZ` задані в `compose.yaml` — сюди їх не пишіть. Перевірка (лише назви):

```bash
sudo ls -la /etc/calories-mcp                   # -rw------- root root telegram.env
sudo sed 's/=.*/=…/' /etc/calories-mcp/telegram.env
```

### 12.3. Запуск

```bash
cd /opt/calories-mcp && git pull --ff-only
… up -d --build                                 # новий образ із calories-mcp-bot; сервер перестворюється (кілька секунд)
… ps                                            # bot: Up (без «healthy» — так і має бути), PORTS порожньо; calories-mcp: (healthy)
… logs --tail=20 bot                            # «calories-mcp-bot started; polling Telegram»
… logs bot | grep -cE '[0-9]{6,}:[A-Za-z0-9_-]{30,}|api\.telegram\.org'   # 0: ні токена, ні URL з ним
```

### 12.4. Перевірка з телефона

| Перевірка | Як | Очікувано |
|---|---|---|
| Сьогодні | надіслати боту `/today` | таблиця «Продукт · г · ккал · Б · Ж · В» і жирний рядок «Разом»; цифри ті самі, що `get_day` у Claude (бот показує їх з одним знаком після крапки, невідоме — «—»); порожній день — один рядок тексту |
| Тиждень | `/week` | 7 рядків днів і жирне «Середнє», як `get_week` у Claude |
| Довідка | будь-який інший текст | «Команди: /today …, /week …» |
| Меню команд | кнопка «/» у чаті | `/today`, `/week` (може з'явитися не одразу) |
| Чужий чат (за бажанням) | написати боту з іншого акаунта | відповіді немає; у `… logs bot` — `ignored an update from another chat` без тексту |
| Лише читання | `sudo ls -la /var/lib/calories-mcp` до й після команд | `calories.db` не змінився (розмір, час); поряд, як і раніше, `-wal` і `-shm` |
| Ліміти й перезапуск | `sudo docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}} {{.HostConfig.LogConfig}} {{.HostConfig.ReadonlyRootfs}}' $(… ps -q bot)` | `unless-stopped {json-file map[max-file:3 max-size:10m]} true` |

### 12.5. Обслуговування бота

- **Ротація токена:** @BotFather → `/revoke` → новий токен у менеджер паролів → `sudo nano /etc/calories-mcp/telegram.env` → `… up -d --force-recreate bot` (`env_file` читається лише під час створення контейнера).
- **Зупинити бота:** `… stop bot` (наступний `… up -d` запустить знову).

| Симптом | Що робити |
|---|---|
| `bot` перезапускається з кодом 2 | У `telegram.env` немає змінної або вона непридатна (токен не вигляду `<цифри>:<секрет>`, chat id не додатне ціле число, зокрема від'ємний id групи) або самого `telegram.env` немає (12.2) — `… logs bot` називає змінну (значення там не буде) |
| `bot` виходить з кодом 1, у логах `Telegram rejected the bot token (401)` | Токен відкликано або вставлено не той — новий токен, як у «Ротації» |
| У логах `getUpdates conflict (409)` | Цим токеном опитує ще хтось (наприклад, `uv run calories-mcp-bot` на Mac) або задано webhook — зупиніть інший процес; бот сам повторює кожні 30 с |
| `Telegram unavailable (…)` | Мережа чи Telegram тимчасово; бот повторює кожні 5 с. Постійно — `curl -sS -o /dev/null -w '%{http_code}\n' https://api.telegram.org/` з хоста |
| Бот відповідає «Не вдалося прочитати щоденник» | `… logs bot` (тип помилки, наприклад `PermissionError` чи `OperationalError`); права теки — як для `unable to open database file` у розділі 9 |
| У логах `handling an update failed: <тип>` | Несподівана помилка на одному повідомленні; бот її пропустив і працює далі (те саме повідомлення не повториться). Повторюється — тип помилки з логу в задачу |
| Бот мовчить на `/today` | Не той chat id у `telegram.env` (у логах `ignored an update from another chat`) — chat id з 12.1 |

## Після деплою

- У репозиторії realbaza (`docs/HOSTING.md`) дописати, що на сервері живе calories-mcp: `/opt/calories-mcp`, `/etc/calories-mcp`, `/var/lib/calories-mcp`, проєкт Compose `calories-mcp`, вузол `calories-mcp` (`tag:calories-mcp`, Funnel), UID 10002. Він **тримає дані на сервері** (щоденник у SQLite): після відновлення сервера з нуля база повертається лише з бекапу (B3). Оновити копію політики `deploy/tailscale-policy.hujson` (тег і `nodeAttrs`). Робиться окремою гілкою і PR **у тому репозиторії** і лише на прохання власника.
- B3 (щоденний бекап бази) у репозиторії є (розділ 10). Поки власник не встановив таймер (10.1), база існує в одному примірнику; після — 14 щоденних копій на сервері й ті, що власник забрав на Mac (10.2).

## Що перевірено локально (13.12.2026, Mac, Docker 29.10.1)

Деталі й таблиця «очікувано → фактично» — [`docs/journal/feat-b2-docker-deploy.md`](../journal/feat-b2-docker-deploy.md). Коротко:

- `docker build` — успішно; образ 261 МБ, arm64 (на сервері збирається під x86 сам).
- Часові пояси в образі є: Debian-пакет `tzdata` (2026f) входить у `python:3.12.16-slim-trixie`, `ZoneInfo("Europe/Kyiv")` працює, `dates.today()` у контейнері = київська дата. Нової залежності не треба.
- Запуск з `--read-only --tmpfs /tmp --cap-drop ALL --no-new-privileges --user 10002:10002`: `healthy`, `/health` 200, `/mcp` без токена 401, `tools/list` — 11, `get_day` відповідає; база в режимі WAL, під час з'єднання поряд `-wal` і `-shm`; `uid=10002`; запис поза `/data` і `/tmp` — `Read-only file system`; у логах токена немає.
- Копія `compose.yaml` (тимчасові файли змінних, назва проєкту `calories-b2-test`): `config` валідний; обидва контейнери `Up`, `calories-mcp` `healthy`, PORTS порожньо, `PortBindings` `{}`; з `tailscale` `getent hosts calories-mcp` → IP сервера (не свій), `http://calories-mcp:8000/health` → 200, `/mcp` → 401; логи обох `{json-file map[max-file:3 max-size:10m]}`, `unless-stopped`, 256 МБ. Усе прибрано `down -v`.
- Сам Funnel, вхід вузла в tailnet, OFF і USDA з IP Hetzner і телефон локально **не перевірялися** (немає ключа Tailscale; це кроки 6–8 на сервері).
- Бекап (B3, 13.12.2026, деталі — [`docs/journal/feat-b3-daily-backup.md`](../journal/feat-b3-daily-backup.md)): `docker run --read-only --user 10002:10002 … --entrypoint calories-mcp-backup` під час роботи сервера (і з відкритою транзакцією запису) зробив `calories-YYYY-MM-DD.db` (файл 600, тека 700); другий контейнер на копії дав `get_day` за два дні байт у байт як живий сервер; форма `docker compose run --rm --no-deps --entrypoint calories-mcp-backup calories-mcp` зі scratch-копією `compose.yaml` працює, контейнер `read_only`, `10002:10002`, `cap_drop ALL`, `no-new-privileges`, bind `/data`, `restart: no`, без портів. Юніти перевірено `systemd-analyze verify` і `systemd-analyze calendar` у `ubuntu:24.04` (systemd 255). Сам таймер на сервері — **не перевірено** (ставить власник, 10.1).

## Джерела

Бекап (B3): backup API у Python — https://docs.python.org/3.12/library/sqlite3.html#sqlite3.Connection.backup ; часовий пояс в `OnCalendar=` — `man systemd.time` (розділ «Calendar Events», приклади `daily UTC`, `weekly Pacific/Auckland`), `Persistent=` і `RandomizedDelaySec=` — `man systemd.timer`.

Ті самі, що в runbook garmin-mcp (перевірено 12.12.2026): параметри контейнера Tailscale https://tailscale.com/docs/features/containers/docker/docker-params ; Docker Compose із сайдкаром https://tailscale.com/kb/1453/quick-guide-docker ; Funnel https://tailscale.com/kb/1223/funnel ; auth keys https://tailscale.com/docs/features/access-control/auth-keys ; uv у Docker https://docs.astral.sh/uv/guides/integration/docker/ ; custom connectors https://support.claude.com/en/articles/11175166-about-custom-connectors-remote-mcp-servers .
