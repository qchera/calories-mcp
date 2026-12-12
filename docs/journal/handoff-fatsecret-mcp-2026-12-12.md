# Handoff: власний FatSecret MCP-сервер на Node/TypeScript
_Дата: 2026-12-12 · Звідки: Claude Duet, задача «Дослідити MCP-сервер для FatSecret на Node» (проєкт Health)_

## Мета
Свій MCP-сервер, щоб Claude читав щоденник FatSecret Андрія і допомагав вносити їжу (вручну вносити йому довго й нудно). Частина проєкту Health: зал, харчування, прогресивне навантаження.

## Контекст і обмеження
- Андрій — fullstack JS/TS (NestJS, React), Lviv; MacBook Pro; IDE для Node — WebStorm.
- Garmin MCP — окремий Python-проєкт у `~/PycharmProjects/garmin-mcp` (бібліотека garminconnect); його вже захостили віддалено, щоб працював з будь-якого пристрою.
- FatSecret MCP — **окремий** проєкт: `~/WebstormProjects/fatsecret-mcp`. Не змішувати з garmin-mcp.
- Порядок, який він задав: спершу дослідження, потім створити папку, потім віддати основну роботу Claude Code.
- Мова спілкування: українська, кожне повідомлення починати з «Андрій».
- Безкоштовний ключ FatSecret API бачить лише каталог продуктів США (англійською). Щоденник при цьому читається й пишеться повністю.

## Що вирішено
- Писати свій сервер на TypeScript (~1–1.5k рядків) — готові сервери або тонкі обгортки без захисту запису, або перевантажені під мультикористувацький хостинг.
- Позичити код: OAuth 1.0-підпис і, за бажання, типи з fliptheweb/fatsecret-mcp (MIT, зберегти копірайт).
- Позичити ідеї: «чернетка → підтвердження» перед записом, повтор продуктів із власного щоденника, підбір відповідника в каталозі США (jaronskijakub/fatsecret-mcp, Python, MIT); список підводних каменів API (madebydia/fatsecret-mcp, Python, MIT).
- Підписувати всі запити через OAuth 1.0 з токеном користувача, OAuth 2.0 не використовувати — щоб не потрібен був білий список IP.
- Секрети вводити лише в терміналі й тримати в macOS Keychain; ніколи не передавати через чат.

## Відкинуто
- **Форк fliptheweb/fatsecret-mcp** (npm `fatsecret-mcp` 0.0.10, 35 комітів, останній 13.11.2026): ~50 інструментів, але відповіді API віддає сирими; помилки «HTTP 200 + {error}» не позначає як помилку; немає чернетки перед записом; ключі API передаються через чат (інструмент `setup_credentials`) і пишуться в `~/.fatsecret-mcp/config.json` без chmod 600; пошук через OAuth 2.0 (білий список IP); `number_of_units` передає «сирим».
- **borgels/mcp-server-fatsecret** (0.3.0, 11 комітів, серп–лист 2026, ліцензія FSL-1.1-ALv2): найякісніший (prepare→commit з HMAC, ідемпотентність, шифроване сховище, 17 файлів тестів), але під спільний хостинг для кількох людей (заголовок X-MCP-User, ключ шифрування, policy-файли) — для одного користувача зайва складність.
- **Yurzs/fatsecret-mcp-server** (MIT, 10 комітів за один день 16.05.2026): фактично не підтримується; токени в env конфігу Claude; логує сирі відповіді щоденника в stderr; перевірка дати обмежена 2020–2030.
- **fcoury/fatsecret-mcp** (MIT, 3 коміти, липень 2025): SDK 0.4.0; заявлене «шифроване сховище» насправді звичайний `writeFile`.
- **Офіційний mcp.fatsecret.com**: лише читання каталогу (4 інструменти), без щоденника, тільки для Premier / Premier Free.
- Інші, не Node: kondratjev/fatsecret-mcp-go (Go, 56 інструментів) — не той стек.

## Ключові дані: FatSecret Platform API (перевірено на platform.fatsecret.com, 11.12.2026)
- **Basic:** безкоштовно, самостійна реєстрація, 5 000 викликів/день, лише дані США, англійська, потрібна атрибуція FatSecret.
- **Premier Free:** безкоштовно після перевірки; підходять студенти, стартапи (<$1M доходу й інвестицій), неприбуткові. Без ліміту викликів; дані теж лише США; відкриває Premier-функції.
- **Premier:** платний, ціна за запитом, 62+ країни, 26 мов. Чи є Україна — не перевірено.
- **Щоденник, вага, профіль** = «Signed and Delegated Requests», лише OAuth 1.0 (3-legged через authentication.fatsecret.com, `oauth_callback=oob` → PIN). Тільки HMAC-SHA1.
- **OAuth 2.0** (client_credentials) — лише публічні дані; токени видаються тільки на IP з білого списку (Basic — окремі IP, Premier — CIDR). OAuth 1.0 теж підписує публічні запити. README madebydia стверджує, що для OAuth 1.0 білий список на практиці не перевіряється — **не підтверджено, перевірити першим тестом**.
- **Умови використання:** ліміт 5 000/день; п. 1.2 — застосунок не має працювати лише у внутрішній мережі, «крім етапу розробки й тестування». Для особистого сервера це сіра зона.
- **Тільки Premier:** `food.create` (свої продукти), `foods.search` v2–v6, локалізація. За borgels — також списки favorites / most eaten / recently eaten (у документації не підтверджено).
- **Працює на Basic з токеном користувача:** `foods.search` v1 (результати враховують його попередні записи), `food.get`, `profile.get`, `food_entries.get.v2`, `food_entries.get_month.v2`, `food_entry.create/edit/delete`, `weight.update`, `weights.get_month`, saved meals, копіювання днів.
- **Воду** API не віддає на жодному тарифі. **Цілі ккал/БЖВ** API не віддає — `profile.get` дає лише зріст, вагу й цільову вагу. Цілі тримати в локальному конфігу.
- Ліміт частоти офіційно не описаний; за jaronskijakub, ~38 запитів за 50 с вже відмовляли → черга ~1 запит/с.

## Підводні камені API (з коду madebydia / jaronskijakub / borgels)
- Назви методів в однині: `food_entry.create`; множина дає error 10 «Unknown method».
- HTTP 200 + `{"error":{"code","message"}}` — треба кидати помилку.
- `number_of_units` рахується в одиницях порції: для порції «100 g» (її `number_of_units=100`) 150 г = `150`, а не `1.5`. Для «1 tbsp» працює як множник.
- `meal` лише breakfast / lunch / dinner / other; «snack» → other.
- `food_entry_name` обовʼязковий; create повертає `{"food_entry_id":{"value":"..."}}`.
- OAuth 1.0: параметри в query або form body, **не** в заголовку Authorization; `request_token` — POST (метод входить у підпис).
- OAuth 1.0 і OAuth 2.0 мають **різні** секрети в тому самому застосунку (consumer key той самий).
- `food_entries.get.v2` на порожній день повертає error 1 «unknown error» → трактувати як порожній день.
- Читання щоденника не віддає метадані порції → дотягувати `food.get` і кешувати.
- Необовʼязкових нутрієнтів може не бути — зберігати `null`, не 0.
- `serving` буває обʼєктом або масивом — нормалізувати.
- Дата = кількість днів від 1970-01-01; «сьогодні» рахувати в Europe/Kyiv, а не в UTC (інакше 00:00–02:00 за Києвом потраплять у вчора).
- Запис не може мати власних калорій — лише `food_id` + `serving_id`. `food_entry.edit` не міняє продукт і дату → лише create + delete.
- На Basic неамериканські продукти: або повтор `food_id`/`serving_id` з його щоденника (працює навіть для продуктів, яких каталог не повертає), або найближчий відповідник із каталогу США під його назвою.

## План сервера
**Стек:** Node 22/24 LTS, TypeScript strict, ESM. MCP SDK v2: `@modelcontextprotocol/server` 2.5.0 (вийшов 08.12.2026, Node ≥20, `zod ^4`), stdio-транспорт з `@modelcontextprotocol/server/stdio`, `registerTool` з `inputSchema: z.object(...)`. Запасний варіант — v1 `@modelcontextprotocol/sdk` 1.32.2. HTTP — вбудований `fetch`. OAuth 1.0 — власні ~60 рядків на `node:crypto` (бібліотека `oauth-1.0a` не оновлювалась з 2022). Тести — vitest + записані фікстури. Dev — `tsx watch`, MCP Inspector, eslint, prettier.
**Секрети:** macOS Keychain через `@napi-rs/keyring` (2.1.2); запасний варіант `~/.config/fatsecret-mcp/config.json` з правами 600.

**Інструменти:**
- `search_foods(query)` — foods.search v1 з токеном користувача.
- `get_food(food_id)` — нормалізовані порції + грами на порцію.
- `get_day(date)` — записи, підсумки, порівняння з цілями.
- `get_range(from, to)` — food_entries.get_month.v2 по днях + середні.
- `recent_foods(days)` — зібрати з його щоденника (замість Premier-методу).
- `draft_entries(items[])` → `draft_id` + прев'ю (грами, ккал, БЖВ, як виглядатиме день). У памʼяті, 30 хв, підпис HMAC.
- `confirm_draft(draft_id)` — пише; ідемпотентний.
- `draft_edit` / `draft_delete` — через ту саму чернетку.
- `repeat_meal(from_date, meal, to_date)` — копія `food_id`/`serving_id` з минулого дня.
- `log_weight(kg, date)` / `get_weights(month)`.
- `check_auth` — без секретів у відповіді.

**Одноразовий логін:** `npm run auth` — CLI в терміналі: прихований ввід consumer key / secret → POST `request_token` → друкує URL authorize → Андрій сам відкриває його в браузері й сам входить у FatSecret → вставляє PIN → access token у Keychain. Токен не має терміну дії; повторний вхід — тим самим CLI.

**Структура:**
```
~/WebstormProjects/fatsecret-mcp/
  package.json  tsconfig.json  .nvmrc  .env.example  README.md  CLAUDE.md
  src/index.ts               # stdio entry
  src/server.ts              # McpServer + реєстрація інструментів
  src/tools/{search,diary,drafts,weight}.ts
  src/fatsecret/{client,oauth1,errors,servings,dates,types}.ts
  src/auth/{cli,store}.ts    # логін CLI + Keychain
  src/drafts/store.ts
  src/config.ts              # цілі ккал/БЖВ
  test/*.test.ts  test/fixtures/*.json
```
**Підключення:** Claude Desktop / Claude Code через stdio (`node dist/index.js`). Для телефону потрібен віддалений Streamable HTTP-сервер з авторизацією (як уже зроблено з Garmin) — окремий етап.

## Відкриті питання (відповідає лише Андрій)
- Лише Claude Desktop/Code чи ще й телефон? Garmin уже захостили віддалено — FatSecret, мабуть, теж треба буде.
- Чи є вже акаунт розробника на platform.fatsecret.com? Чи подавати заявку на Premier Free як студент (дасть свої продукти з точними БЖВ з етикетки)?
- У щоденнику переважно українські продукти? Від цього залежить, наскільки важливий повтор із щоденника.
- Чи ок macOS Keychain для токенів?
- Чи робити 15-хвилинну пробу fliptheweb через `npx` з env-змінними, щоб побачити, що Basic-ключ реально віддає з його щоденника (зокрема `food.get` для неамериканських `food_id`)?

## Наступні кроки
1. Отримати відповіді на відкриті питання.
2. Андрій сам реєструє застосунок на platform.fatsecret.com і бере consumer key та OAuth 1.0-секрет.
3. Створити `~/WebstormProjects/fatsecret-mcp` і передати план Claude Code.
4. Етап 1: OAuth 1.0-клієнт + `npm run auth` + `get_day`. Перший живий тест: чи працюють запити без білого списку IP і чи `food.get` віддає його неамериканські продукти.
5. Етап 2: пошук, чернетка/підтвердження, повтор, вага, цілі.
6. Етап 3 (за потреби): віддалений хостинг для телефону.

## Інструкція для нового агента
- Українською, починати з «Андрій»; спершу рекомендація, коротко.
- Нічого не встановлювати й не створювати папки без його «так».
- Ніколи не просити секрети FatSecret у чаті; у FatSecret він входить сам.
- Не змішувати з `~/PycharmProjects/garmin-mcp`.
- Ціни/тарифи називати одразу з поясненням, що це таке.
- Позиченим кодом з fliptheweb зберігати MIT-копірайт; код borgels (FSL) не копіювати.

## Файли та артефакти
- Цей handoff — `handoff-fatsecret-mcp-2026-12-12.md`.
- Дослідження від 11.12 — `fatsecret-mcp-research.md` (той самий зміст, коротша версія).
- Репозиторії: github.com/fliptheweb/fatsecret-mcp, github.com/borgels/mcp-server-fatsecret, github.com/jaronskijakub/fatsecret-mcp, github.com/madebydia/fatsecret-mcp, github.com/Yurzs/fatsecret-mcp-server, github.com/fcoury/fatsecret-mcp.
- Документація: platform.fatsecret.com/api-editions, /docs/guides/authentication, /docs/guides/authentication/oauth2, /docs/guides/authentication/oauth1/three-legged, /terms.
