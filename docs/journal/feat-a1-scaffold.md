# Журнал задачі A1 — каркас сервера

- PR: #1 (https://github.com/qchera/calories-mcp/pull/1)
- Гілка: `feat/a1-scaffold`

## Що зроблено

- Каркас stdio MCP-сервера `calories-mcp`: `pyproject.toml` (uv, Python 3.12, mcp 2.3.0), ruff, pytest, анотації `READ_ONLY` / `WRITES_LOCAL_DB`, `CaloriesError`.
- CI (тести, лінт, перевірки PR) і ліцензія MIT.
- Рефакторинг після `/simplify`: `CaloriesError` — підклас `ToolError`, власні обгортки замінено на `add_tool`, сервер будується в `main()`.

Подробиці й перевірки — запис A1 у [`backlog-closed.md`](./backlog-closed.md).

## Рев'ю

Раунд `/simplify` (13.12.2026) окремого рядка не має: його головна знахідка — обгортка `_tool_errors` губила повідомлення помилки в `async def` інструментах. Це відтворено на старому коді, і тепер це перевіряє тест з асинхронним інструментом (`echo_async` у `test_calories_error_message_reaches_the_model`).

| # | Раунд | Зауваження | Тест | Статус |
| --- | --- | --- | --- | --- |
| 1 | `/code-review high`, 13.12.2026 | `add_tool` мав типове `annotations=READ_ONLY`: інструмент запису чи видалення без явних анотацій оголошувався б як «лише читання» й не руйнівний, і клієнт міг би запустити, наприклад, `delete_entry` без підтвердження. Виправлено: `annotations` — обов'язковий іменований параметр без типового значення. | `tests/test_server.py::test_add_tool_requires_annotations` | виправлено; тест падав до виправлення (`DID NOT RAISE TypeError`) і проходить після |
| 2 | `/code-review medium`, 13.12.2026 | У `pr-hygiene.yml` шаблон `co-authored-by:[^\n]*(…)`: GNU grep читає `\n` у дужках як два символи, тож трейлер з літерою «n» перед назвою бота (`Co-Authored-By: Sonnet via …`) проходив | Скрипт з grep у контейнері `ubuntu:24.04`: старий шаблон — exit 1 (пропустив), новий `.*` — exit 0 (зловив). Автотесту немає: це регулярний вираз у YAML воркфлоу, перевіряється запуском grep | виправлено |
