# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Personal calorie tracker as an MCP server: the owner logs what they ate through Claude (mostly from the phone), and the server keeps a personal food library and diary in SQLite and reports macros (kcal, protein, fat, carbs) per item and per day/week. Part of the owner's Claude "Health" project, next to `~/PycharmProjects/garmin-mcp` — reuse its approaches (uv, ruff, pytest, MCP SDK, Docker, bearer token, error mapping), never import or mix its code.

Status: Stages A and B done: library, diary, recipes, OFF, USDA; HTTP server on the VPS with daily backups. Next: stage C (Telegram bot).

## Commands

```bash
uv sync                                       # install deps into .venv (Python 3.12, see .python-version)
uv run pytest                                 # all tests (no network)
uv run pytest tests/test_server.py::test_name # a single test
uv run ruff check .                           # lint
uv run ruff format .                          # format
uv run calories-mcp                           # run the server over stdio
uv run calories-mcp --http                    # run over Streamable HTTP (needs CALORIES_MCP_TOKEN, D12)
uv run calories-mcp-token                     # print a new random bearer token
uv run calories-mcp-backup                    # back up CALORIES_MCP_DB to <db dir>/backups, keep 14 (B3)
uv run calories-mcp-bot                       # Telegram bot /today, /week (needs CALORIES_MCP_TELEGRAM_TOKEN and _CHAT_ID, D16)
sudo docker compose -f deploy/docker/compose.yaml up -d --build   # on the VPS only (owner): docs/deploy/hetzner.md
```

## Documentation

| File | Holds |
| --- | --- |
| `docs/ROADMAP.md` | Stages: done / in progress / next |
| `docs/BACKLOG.md` | Open tasks only, with IDs and "done when" |
| `docs/DECISIONS.md` | The owner's decisions (D1…) — record new ones there when made |
| `docs/DESIGN.md` | Data model, tools, external APIs, deploy — the technical plan |
| `docs/deploy/hetzner.md` | Runbook for the owner: deploy to the Hetzner VPS (Docker Compose + Tailscale Funnel) |
| `docs/journal/` | History: research, handoffs, closed backlog items, per-task journals |

- A closed or dropped backlog item **moves** to `docs/journal/backlog-closed.md` (its section, `[x]`, same ID, date, what was done) in the same commit as the code. IDs are never reused; no counters.
- `docs/ROADMAP.md` is updated after every finished stage; `docs/DESIGN.md` changes in the same commit as the code it describes.

## Rules

- Scope is only the basics (D5): what was eaten, grams, macros per item and totals. No advice, meal plans or Google Docs writing — don't add them unasked.
- The personal food library is the primary source (D2); Open Food Facts and USDA are reached only to add a new product, and a found product is never saved without an explicit `save_food`.
- "Today" is computed in `Europe/Kyiv`, never UTC. A missing nutrient is `NULL`, not 0.
- The Open Food Facts and USDA User-Agent is a generic client name — never the owner's email or other personal data.
- Secrets (bearer token, USDA key in `USDA_FDC_API_KEY` (D11), Telegram bot token) live outside the repo; never ask for them in chat, never print or log their values. Ask before adding any new env variable or dependency.
- The SQLite database and its backups never go into git. Test fixtures are synthetic.

## Repository conventions

- README and `docs/` are in Ukrainian; code, identifiers and comments in English; commits in English (Conventional Commits).
