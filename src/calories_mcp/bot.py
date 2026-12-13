"""The Telegram bot (stage C, D6, D16): `calories-mcp-bot` shows the diary as tables.

Read-only: it never writes to the database and uses no LLM (D6). Commands from the owner's chat:
`/today` (today's items, Kyiv date) and `/week` (the 7 days ending today, with averages); any
other message from the owner gets a short help. A message from any other chat gets no reply and
no API call at all; only a one-line "ignored" log without its text or sender.

Transport (D16): the Bot API directly over httpx2, no bot library. Long polling with
`getUpdates` (`timeout=POLL_TIMEOUT_S`, `allowed_updates=["message"]`); `offset` moves past
every update received, answered or not, so nothing is redelivered. Replies are
`sendRichMessage` with `blocks` (heading, paragraph, table), not Markdown: food names go into
`RichText` as they are, with nothing to escape. `setMyCommands` once at start (its failure is
only logged).

Numbers are exactly what `diary.get_day` / `diary.get_week` return (already one decimal);
display only formats them with one decimal (`fmt`), dot separator. A nutrient that is `None`
shows as "—", never 0. Portions (a recipe logged by portions has no grams) show as "N порц.".

The database (`CALORIES_MCP_DB`) is opened read-only (`file:…?mode=ro`, as in `backup.py`) and
fresh for each command, so new entries show at once; no migrations.

Env: `CALORIES_MCP_TELEGRAM_TOKEN` (the bot token) and `CALORIES_MCP_TELEGRAM_CHAT_ID` (the
owner's private chat id, a positive integer). A negative id (a group or channel) is refused: the
owner check looks only at the chat, so every member of a group could read the diary. Missing or
invalid: a message on stderr naming the variable, never its value, and exit code 2 (like
`remote.py`).

The token is part of every request URL (`/bot<token>/<method>`), so it must never reach a log:
- the httpx2/httpcore2 loggers (which log request URLs at INFO/DEBUG) are set to WARNING in
  `main`, right after the logging setup;
- an HTTP failure is logged by its exception type or HTTP status only, never `str(error)`, the
  request or the URL (httpx2 errors may carry the URL), and is re-raised `from None`.

Errors never stop the loop: a network error, timeout, 5xx or unreadable answer is logged and
retried after `BACKOFF_S`; 429 waits `retry_after`; 409 (another getUpdates or a webhook)
waits `CONFLICT_BACKOFF_S`. 401 from `getUpdates` means the token was revoked: exit 1. A
database or file-system error (`sqlite3.Error`, `OSError`, e.g. `/data` with the wrong owner)
gets the `READ_FAILED` reply. Any other exception while handling one update is logged by its
type name only (never `str(error)`, which may hold anything) and the next update is handled:
the offset is already past it, so it is not replayed after a restart (no crash loop).
"""

import logging
import os
import re
import signal
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import httpx2

from calories_mcp import dates, db, diary, external
from calories_mcp.errors import ConfigError
from calories_mcp.library import MACROS

PROG = "calories-mcp-bot"
TOKEN_ENV = "CALORIES_MCP_TELEGRAM_TOKEN"
CHAT_ID_ENV = "CALORIES_MCP_TELEGRAM_CHAT_ID"
API_URL = "https://api.telegram.org"
POLL_TIMEOUT_S = 50
# The read timeout must outlast the long poll; connecting and sending are quick.
HTTP_TIMEOUT = httpx2.Timeout(10.0, read=POLL_TIMEOUT_S + 15)
BACKOFF_S = 5.0
CONFLICT_BACKOFF_S = 30.0
MAX_RETRY_AFTER_S = 300.0
# A bot token as BotFather issues it: "<bot id>:<secret>".
_TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{30,}")
_CHAT_ID = re.compile(r"[0-9]+")
HTTP_LOGGERS = ("httpx2", "httpcore2", "httpx", "httpcore")

HELP = "Команди: /today — що з'їдено сьогодні, /week — підсумок за 7 днів."
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд")
MACRO_HEADERS = ("ккал", "Б", "Ж", "В")
NULL = "—"
READ_FAILED = "Не вдалося прочитати щоденник; спробуйте пізніше."

log = logging.getLogger("calories_mcp.bot")


def load_token() -> str:
    """CALORIES_MCP_TELEGRAM_TOKEN without whitespace at either end, shaped like
    `<digits>:<secret>`; ConfigError otherwise (no value in the message)."""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        raise ConfigError(f"{TOKEN_ENV} is not set: put the bot token from @BotFather there.")
    if not _TOKEN.fullmatch(token):
        raise ConfigError(
            f"{TOKEN_ENV} does not look like a bot token from @BotFather "
            "(<digits>:<letters, digits, _ or ->)."
        )
    return token


def load_chat_id() -> int:
    """CALORIES_MCP_TELEGRAM_CHAT_ID as a positive integer (the owner's private chat);
    ConfigError otherwise, also for a group or channel id (negative)."""
    raw = os.environ.get(CHAT_ID_ENV, "").strip()
    if not raw:
        raise ConfigError(f"{CHAT_ID_ENV} is not set: put the owner's Telegram chat id there.")
    if not _CHAT_ID.fullmatch(raw) or int(raw) == 0:
        raise ConfigError(
            f"{CHAT_ID_ENV} must be the positive id of the owner's private chat with the bot "
            "(a group or channel id is not accepted: every member could read the diary)."
        )
    return int(raw)


def quiet_http_logs() -> None:
    """httpx2 logs every request URL at INFO, and the URL holds the token (module docstring)."""
    for name in HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


# --- Bot API -----------------------------------------------------------------------------


class TelegramUnavailable(Exception):
    """No usable answer (network, timeout, 5xx, unreadable); the message has no URL."""


class TelegramError(Exception):
    """The Bot API answered `ok: false`: its error code and description (no URL)."""

    def __init__(self, code: int, description: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {code}: {description}")
        self.code = code
        self.retry_after = retry_after


class TelegramApi:
    """`call(method, payload)` → the `result` of a Bot API method. `transport` is for tests."""

    def __init__(self, token: str, transport: httpx2.BaseTransport | None = None) -> None:
        self._http = external.http_client(f"{API_URL}/bot{token}", transport, timeout=HTTP_TIMEOUT)

    def close(self) -> None:
        self._http.close()

    def call(self, method: str, payload: dict[str, Any]) -> Any:
        try:
            response = self._http.post(f"/{method}", json=payload)
        except httpx2.TimeoutException:
            raise TelegramUnavailable(f"{method}: timeout") from None
        except httpx2.HTTPError as error:
            raise TelegramUnavailable(f"{method}: {type(error).__name__}") from None
        if response.status_code >= 500:
            raise TelegramUnavailable(f"{method}: HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise TelegramUnavailable(f"{method}: unreadable answer (HTTP {response.status_code})")
        if data.get("ok") is True:
            return data.get("result")
        code = data.get("error_code")
        parameters = data.get("parameters")
        retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
        raise TelegramError(
            code if isinstance(code, int) else response.status_code,
            str(data.get("description") or "")[:200],
            float(retry_after) if isinstance(retry_after, int | float) else None,
        )


# --- Rich message blocks -----------------------------------------------------------------


def fmt(value: float | None) -> str:
    """A number as shown: one decimal (what get_day/get_week return), "—" when unknown."""
    return NULL if value is None else f"{value:.1f}"


def bold(text: str) -> dict[str, Any]:
    return {"type": "bold", "text": text}


def cell(
    text: str | None, *, align: str = "right", header: bool = False, strong: bool = False
) -> dict[str, Any]:
    """A table cell; `text=None` is an invisible cell (Bot API: text omitted)."""
    out: dict[str, Any] = {"align": align, "valign": "middle"}
    if text is not None:
        out["text"] = bold(text) if strong else text
    if header:
        out["is_header"] = True
    return out


def heading(text: str) -> dict[str, Any]:
    return {"type": "heading", "text": text, "size": 2}


def paragraph(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "text": text}


def table(cells: list[list[dict[str, Any]]]) -> dict[str, Any]:
    return {
        "type": "table",
        "cells": cells,
        "is_bordered": True,
        "is_striped": True,
        "is_compact": True,
    }


def day_label(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def amount(entry: dict[str, Any]) -> str:
    """Grams, or portions for a recipe logged by portions (it has no grams)."""
    if entry["grams"] is None and entry.get("portions") is not None:
        return f"{entry['portions']:g} порц."
    return fmt(entry["grams"])


def macro_cells(src: dict[str, Any], strong: bool = False) -> list[dict[str, Any]]:
    """The kcal, protein, fat and carbs cells of `src` (an entry, totals, a day or averages)."""
    return [cell(fmt(src[field]), strong=strong) for field in MACROS]


def today_blocks(day: dict[str, Any]) -> list[dict[str, Any]]:
    """`/today` from `diary.get_day`: a table of the items and a bold totals row."""
    title = f"Сьогодні, {day_label(date.fromisoformat(day['date']))}"
    if not day["entries"]:
        return [paragraph(f"{title}: записів ще немає.")]
    header = [
        cell("Продукт", align="left", header=True),
        cell("г", header=True),
        *(cell(name, header=True) for name in MACRO_HEADERS),
    ]
    rows = [
        [
            cell(entry["name"], align="left"),
            cell(amount(entry)),
            *macro_cells(entry),
        ]
        for entry in day["entries"]
    ]
    totals = day["totals"]
    total_row = [
        cell("Разом", align="left", strong=True),
        cell(None),
        *macro_cells(totals, strong=True),
    ]
    blocks = [heading(title), table([header, *rows, total_row])]
    if totals["incomplete"]:
        blocks.append(
            paragraph(
                f"{NULL} — невідомо; у сумі лише відомі значення "
                f"(позицій з невідомим: {totals['incomplete']})."
            )
        )
    return blocks


def week_blocks(week: dict[str, Any]) -> list[dict[str, Any]]:
    """`/week` from `diary.get_week`: one row per day and a bold averages row."""
    start, end = date.fromisoformat(week["start"]), date.fromisoformat(week["end"])
    title = f"Тиждень {start.strftime('%d.%m')}–{day_label(end)}"
    average = week["average"]
    if not average["days_with_entries"]:
        return [paragraph(f"{title}: записів немає.")]
    header = [
        cell("День", align="left", header=True),
        *(cell(name, header=True) for name in MACRO_HEADERS),
    ]
    rows = []
    for day in week["days"]:
        when = date.fromisoformat(day["date"])
        label = f"{WEEKDAYS[when.weekday()]} {when.strftime('%d.%m')}"
        rows.append([cell(label, align="left"), *macro_cells(day)])
    average_row = [
        cell("Середнє", align="left", strong=True),
        *macro_cells(average, strong=True),
    ]
    note = f"Середнє — за дні із записами: {average['days_with_entries']}."
    if average["days_incomplete"]:
        note += f" Днів із невідомими значеннями ({NULL}): {average['days_incomplete']}."
    return [heading(title), table([header, *rows, average_row]), paragraph(note)]


# Each command: its menu description, the diary read and the blocks it is shown as.
HANDLERS: dict[
    str, tuple[str, Callable[..., dict[str, Any]], Callable[..., list[dict[str, Any]]]]
] = {
    "today": ("Сьогодні: що з'їдено, КБЖВ і сума", diary.get_day, today_blocks),
    "week": ("Тиждень: суми по днях і середні", diary.get_week, week_blocks),
}
COMMANDS = [
    {"command": name, "description": description} for name, (description, _, _) in HANDLERS.items()
]


# --- The bot -----------------------------------------------------------------------------


def command_of(text: str) -> str | None:
    """ "/today", "/today@my_bot", "/TODAY extra" → "today"; not a command → None."""
    first = (text.split(maxsplit=1) or [""])[0]
    if not first.startswith("/"):
        return None
    return first[1:].split("@", 1)[0].lower()


class Bot:
    """One owner, one database; `step()` is one poll with its error handling."""

    def __init__(
        self,
        api: TelegramApi,
        chat_id: int,
        db_path: Path,
        today: Callable[[], date] = dates.today,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api = api
        self.chat_id = chat_id
        self.db_path = db_path
        self.today = today
        self.sleep = sleep
        self.offset: int | None = None

    def connect(self) -> sqlite3.Connection:
        """A read-only connection (`mode=ro`): no migration, no write can succeed."""
        return db.connect_readonly(self.db_path)

    def reply_blocks(self, text: str) -> list[dict[str, Any]]:
        command = command_of(text)
        if command not in HANDLERS:
            return [paragraph(HELP)]
        _, read, blocks = HANDLERS[command]
        try:
            if not self.db_path.is_file():
                return [paragraph("Щоденника ще немає: жодного запису.")]
            with closing(self.connect()) as conn:
                return blocks(read(conn, self.today()))
        except (sqlite3.Error, OSError) as error:
            log.warning("reading the diary failed: %s", type(error).__name__)
            return [paragraph(READ_FAILED)]

    def send(self, blocks: list[dict[str, Any]]) -> None:
        payload = {"chat_id": self.chat_id, "rich_message": {"blocks": blocks}}
        try:
            self.api.call("sendRichMessage", payload)
        except (TelegramError, TelegramUnavailable) as error:
            log.warning("sendRichMessage failed: %s", error)

    def handle(self, update: dict[str, Any]) -> None:
        message = update.get("message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat")
        if not isinstance(chat, dict) or chat.get("id") != self.chat_id:
            log.info("ignored an update from another chat")
            return
        text = message.get("text")
        self.send(self.reply_blocks(text if isinstance(text, str) else ""))

    def poll(self) -> None:
        """One getUpdates; every update moves the offset past it, then is handled. An
        unexpected error in one update is logged by type only; the next one is handled."""
        payload: dict[str, Any] = {"timeout": POLL_TIMEOUT_S, "allowed_updates": ["message"]}
        if self.offset is not None:
            payload["offset"] = self.offset
        updates = self.api.call("getUpdates", payload)
        for update in updates if isinstance(updates, list) else []:
            if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
                continue
            self.offset = max(self.offset or 0, update["update_id"] + 1)
            try:
                self.handle(update)
            # Last resort, on purpose: one bad update must not stop the bot (a crash loop after
            # each restart otherwise); the type name only, `str(error)` may hold anything.
            except Exception as error:  # noqa: BLE001
                log.error("handling an update failed: %s", type(error).__name__)

    def step(self) -> None:
        """`poll()`, with errors logged and waited out; exits 1 on 401 (token revoked)."""
        try:
            self.poll()
        except TelegramUnavailable as error:
            log.warning("Telegram unavailable (%s); retrying in %g s", error, BACKOFF_S)
            self.sleep(BACKOFF_S)
        except TelegramError as error:
            if error.code == 401:
                log.error("Telegram rejected the bot token (401): check %s", TOKEN_ENV)
                raise SystemExit(1) from None
            if error.code == 409:
                log.error(
                    "getUpdates conflict (409): another bot process polls with this token, "
                    "or a webhook is set; retrying in %g s",
                    CONFLICT_BACKOFF_S,
                )
                self.sleep(CONFLICT_BACKOFF_S)
            elif error.code == 429 and error.retry_after:
                log.warning("rate limited (429); waiting %g s", error.retry_after)
                self.sleep(min(error.retry_after, MAX_RETRY_AFTER_S))
            else:
                log.warning("getUpdates failed (%s); retrying in %g s", error, BACKOFF_S)
                self.sleep(BACKOFF_S)

    def start(self) -> None:
        """Register the command menu; a failure is logged, the bot runs anyway."""
        try:
            self.api.call("setMyCommands", {"commands": COMMANDS})
        except (TelegramError, TelegramUnavailable) as error:
            log.warning("setMyCommands failed: %s", error)

    def run(self) -> None:
        self.start()
        log.info("%s started; polling Telegram", PROG)
        while True:
            self.step()


class Terminated(KeyboardInterrupt):
    """Raised by `stop_on_sigterm`: a SIGTERM stops the bot the way Ctrl+C does."""


def stop_on_sigterm(_signum: int, _frame: object) -> None:
    """In the container the bot is PID 1, and the kernel drops a signal with default handling
    for PID 1, so without this `docker compose stop` waits 10 s and SIGKILLs it (exit 137).
    Raised in the main thread, it interrupts the blocking long poll or a backoff sleep."""
    raise Terminated


def main() -> None:
    """`calories-mcp-bot`: check the env, then poll forever. Exits 2 on a bad config; SIGTERM
    or Ctrl+C: one log line, the HTTP client closed, exit 0."""
    try:
        token = load_token()
        chat_id = load_chat_id()
    except ConfigError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s"
    )
    quiet_http_logs()
    api = TelegramApi(token)
    signal.signal(signal.SIGTERM, stop_on_sigterm)
    try:
        Bot(api, chat_id, db.db_path()).run()
    except KeyboardInterrupt as stop:
        log.info("%s stopped (%s)", PROG, "SIGTERM" if isinstance(stop, Terminated) else "SIGINT")
    finally:
        api.close()
