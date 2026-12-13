# Закриті задачі беклогу

Задачі з [`../BACKLOG.md`](../BACKLOG.md), які зроблено або скасовано: той самий ID, дата і що саме зроблено. Задача переїжджає сюди в тому самому коміті, що й код, який її закриває; текст не скорочується.

---

## A. MCP-сервер (локально, stdio)

- [x] **A1. Каркас за зразком garmin-mcp** · `M` · зроблено 13.12.2026
      `pyproject.toml` (uv, Python 3.12), ruff, pytest, точка входу `calories-mcp` — лише stdio. Режим `--http` і `calories-mcp-token` — у B1. Версії MCP SDK і бібліотек перевірити через Context7. **Готово, коли:** `uv run pytest` і `uv run ruff check .` зелені, сервер стартує по stdio й видає порожній список інструментів.
      Зроблено: `pyproject.toml` (mcp 2.3.0, лише ця залежність), `server.py` з `_register`, анотаціями `READ_ONLY` / `WRITES_LOCAL_DB` і перетворенням `CaloriesError` на `ToolError`; 7 тестів. Перевірено: pytest — 7 passed, `ruff check` і `ruff format --check` чисті, stdio `tools/list` → `[]`.
      Після `/simplify` (13.12.2026): `CaloriesError` тепер підклас `ToolError`, обгортку `_tool_errors` прибрано (вона ламала `async def` інструменти — повідомлення губилось, відтворено на старому коді); `ToolSpec`/`_register` замінено на `add_tool(server, fn, *, annotations=READ_ONLY, **kwargs)`; сервер будується в `main()`, а не при імпорті. Тестів — 9, включно з асинхронним інструментом.
      Після `/code-review high` (13.12.2026): `annotations` у `add_tool` — обов'язковий параметр без значення за замовчуванням, щоб інструмент, який пише чи видаляє, не оголосився «лише читання» через пропуск. Тестів — 10. Журнал рев'ю — `feat-a1-scaffold.md`.
