"""The Telegram bot (C2): owner check, /today and /week tables against get_day/get_week, env
checks, the token never in logs, read-only database. Telegram is a `httpx2.MockTransport`; no
network (`conftest.no_network`)."""

import json
import logging
import signal
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import httpx2
import pytest
from helpers import NOW, TODAY, log, save_food

from calories_mcp import bot, diary, recipes
from calories_mcp.recipes import RecipeItem

OWNER = 424242
STRANGER = 777
TOKEN = "123456789:TEST-fake-token_abcdefghijklmnopqrstu"
SECRET = TOKEN.split(":", 1)[1]
API_URL_WITH_TOKEN = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
# The four nutrient columns in display order; spelled out here as the oracle, not library.MACROS.
NUTRIENTS = ("kcal", "protein", "fat", "carbs")
CONFLICT = httpx2.Response(409, json={"ok": False, "error_code": 409, "description": "Conflict"})


class FakeTelegram:
    """A Bot API stand-in: answers `getUpdates` from a queue (then an empty list), anything
    else `ok: true`; `fail` maps a method to a Response or an exception. Records every call as
    (method, json body)."""

    def __init__(self):
        self.updates: list[list[dict]] = []
        self.fail: dict[str, object] = {}
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        method = request.url.path.rsplit("/", 1)[1]
        assert request.url.path == f"/bot{TOKEN}/{method}"
        body = json.loads(request.content)
        self.calls.append((method, body))
        failure = self.fail.get(method)
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, httpx2.Response):
            return failure
        if method == "getUpdates":
            result = self.updates.pop(0) if self.updates else []
        else:
            result = True
        return httpx2.Response(200, json={"ok": True, "result": result})

    def sent(self) -> list[dict]:
        return [body for method, body in self.calls if method == "sendRichMessage"]


@pytest.fixture
def restore_http_log_levels():
    """`main` (via `quiet_http_logs`) sets the httpx2 loggers to WARNING for the whole process
    (that is the point); put them back so other modules' tests still see httpx2's request
    lines."""
    levels = {name: logging.getLogger(name).level for name in bot.HTTP_LOGGERS}
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


@pytest.fixture
def telegram():
    return FakeTelegram()


@pytest.fixture
def make_bot(telegram, tmp_db):
    sleeps: list[float] = []
    apis: list[bot.TelegramApi] = []

    def make(today: date = TODAY) -> bot.Bot:
        api = bot.TelegramApi(TOKEN, transport=httpx2.MockTransport(telegram))
        apis.append(api)
        made = bot.Bot(api, OWNER, tmp_db, today=lambda: today, sleep=sleeps.append)
        made.sleeps = sleeps
        return made

    yield make
    for api in apis:
        api.close()


def message(update_id: int, text: str, chat_id: int = OWNER) -> dict:
    return {
        "update_id": update_id,
        "message": {"message_id": update_id, "chat": {"id": chat_id}, "text": text},
    }


def ask(make_bot, telegram, text: str, today: date = TODAY) -> dict:
    """The owner sends `text`; returns the one sendRichMessage body."""
    telegram.updates.append([message(1, text)])
    make_bot(today).poll()
    (sent,) = telegram.sent()
    return sent


def plain(text) -> str:
    """RichText → its string (unwraps bold)."""
    if isinstance(text, str):
        return text
    return plain(text["text"])


def kinds(sent: dict) -> list[str]:
    return [b["type"] for b in sent["rich_message"]["blocks"]]


def block(sent: dict, kind: str) -> dict:
    (found,) = [b for b in sent["rich_message"]["blocks"] if b["type"] == kind]
    return found


def rows(sent: dict) -> list[list[str | None]]:
    cells = block(sent, "table")["cells"]
    return [[plain(c["text"]) if "text" in c else None for c in row] for row in cells]


def shown(value):
    """The documented display rounding: one decimal, None → "—"."""
    return "—" if value is None else f"{value:.1f}"


@pytest.fixture
def diary_day(conn):
    """Several items today, one food with an unknown protein, one recipe by portions."""
    granola = save_food(conn, name="Гранола | *axa*", serving_g=40.0)["id"]
    yogurt = save_food(conn, name="Йогурт 2%", kcal=63.3, protein=4.7, fat=2.0, carbs=6.6)["id"]
    mystery = save_food(conn, name="Хліб", kcal=250.0, protein=None, fat=3.1, carbs=48.0)["id"]
    soup = recipes.save_recipe(
        conn, name="Борщ", items=[RecipeItem(food_id=yogurt, grams=500)], portions=4
    )["id"]
    log(
        conn,
        {"food_id": granola, "grams": 55.5},
        {"food_id": yogurt, "grams": 173},
        {"food_id": mystery, "grams": 61.3},
        {"recipe_id": soup, "portions": 1.5},
    )
    log(conn, {"food_id": yogurt, "grams": 91.7}, day=TODAY - timedelta(days=2))
    log(conn, {"food_id": mystery, "grams": 30}, day=TODAY - timedelta(days=4))
    return conn


# --- 1. only the owner ---------------------------------------------------------------------


def test_an_update_from_another_chat_gets_no_reply_and_the_offset_advances(
    make_bot, telegram, caplog
):
    caplog.set_level(logging.INFO)
    telegram.updates.append([message(41, "/today", STRANGER), message(42, "секрет", STRANGER)])
    made = make_bot()

    made.poll()
    made.poll()

    assert telegram.sent() == []
    assert [method for method, _ in telegram.calls] == ["getUpdates", "getUpdates"]
    assert made.offset == 43
    assert telegram.calls[1][1]["offset"] == 43
    assert "секрет" not in caplog.text and str(STRANGER) not in caplog.text
    assert caplog.text.count("ignored an update from another chat") == 2


def test_get_updates_asks_for_messages_with_a_long_poll(make_bot, telegram):
    make_bot().poll()

    ((method, body),) = telegram.calls
    assert method == "getUpdates"
    assert body == {"timeout": bot.POLL_TIMEOUT_S, "allowed_updates": ["message"]}


def test_the_owner_gets_help_for_other_text(make_bot, telegram):
    for update_id, text in enumerate(["привіт", "/start", "/delete 5", ""], 1):
        telegram.updates.append([message(update_id, text)])
    made = make_bot()
    for _ in range(4):
        made.poll()

    sent = telegram.sent()
    assert len(sent) == 4
    for body in sent:
        assert body["chat_id"] == OWNER
        assert plain(block(body, "paragraph")["text"]) == bot.HELP


def test_commands_are_registered_once_at_start(make_bot, telegram):
    make_bot().start()

    assert telegram.calls == [("setMyCommands", {"commands": bot.COMMANDS})]
    assert {c["command"] for c in bot.COMMANDS} == {"today", "week"}


@pytest.mark.parametrize("text", ["/today", "/today@calories_bot", "/TODAY extra"])
def test_command_parsing(text):
    assert bot.command_of(text) == "today"


# --- 2. /today -----------------------------------------------------------------------------


def test_today_table_equals_get_day(diary_day, make_bot, telegram):
    day = diary.get_day(diary_day, TODAY)
    assert len(day["entries"]) == 4

    sent = ask(make_bot, telegram, "/today")

    assert sent["chat_id"] == OWNER
    assert plain(block(sent, "heading")["text"]) == "Сьогодні, 13.12.2026"
    header, *items, total = rows(sent)
    assert header == ["Продукт", "г", "ккал", "Б", "Ж", "В"]
    assert len(items) == len(day["entries"])
    for row, entry in zip(items, day["entries"], strict=True):
        assert row[0] == entry["name"]  # as is, nothing escaped
        expected_amount = shown(entry["grams"]) if entry["grams"] is not None else "1.5 порц."
        assert row[1] == expected_amount
        assert row[2:] == [shown(entry[field]) for field in NUTRIENTS]
    totals = day["totals"]
    assert total == [
        "Разом",
        None,
        *(shown(totals[f]) for f in NUTRIENTS),
    ]
    # Numbers really are get_day's, not recomputed: the shown total parses back to it.
    assert float(total[2]) == totals["kcal"]


def test_today_shows_an_unknown_nutrient_as_a_dash_never_zero(diary_day, make_bot, telegram):
    sent = ask(make_bot, telegram, "/today")

    bread = next(row for row in rows(sent) if row[0] == "Хліб")
    assert bread[3] == "—"
    assert "0.0" not in bread
    assert "невідомо" in plain(block(sent, "paragraph")["text"])


def test_today_table_shape_is_what_telegram_accepts(diary_day, make_bot, telegram):
    """Cells need align and valign; the totals row is bold; numbers right-aligned."""
    sent = ask(make_bot, telegram, "/today")
    table = block(sent, "table")

    assert table["is_bordered"] and table["is_striped"] and table["is_compact"]
    assert set(sent) == {"chat_id", "rich_message"}
    assert set(sent["rich_message"]) == {"blocks"}
    for row in table["cells"]:
        for c in row:
            assert c["align"] in ("left", "center", "right")
            assert c["valign"] in ("top", "middle", "bottom")
    assert all(c.get("is_header") for c in table["cells"][0])
    assert [c["align"] for c in table["cells"][1]] == ["left"] + ["right"] * 5
    assert all(c["text"]["type"] == "bold" for c in table["cells"][-1] if "text" in c)
    assert block(sent, "heading")["size"] in range(1, 7)


# --- 3. /week ------------------------------------------------------------------------------


def test_week_rows_and_averages_equal_get_week(diary_day, make_bot, telegram):
    week = diary.get_week(diary_day, TODAY)

    sent = ask(make_bot, telegram, "/week")

    assert plain(block(sent, "heading")["text"]) == "Тиждень 07.12–13.12.2026"
    header, *days, average = rows(sent)
    assert header == ["День", "ккал", "Б", "Ж", "В"]
    assert [row[0] for row in days] == [
        "Пн 07.12", "Вт 08.12", "Ср 09.12", "Чт 10.12", "Пт 11.12", "Сб 12.12", "Нд 13.12",
    ]  # fmt: skip
    for row, day in zip(days, week["days"], strict=True):
        assert row[1:] == [shown(day[field]) for field in NUTRIENTS]
    expected = week["average"]
    assert average == [
        "Середнє",
        *(shown(expected[f]) for f in NUTRIENTS),
    ]
    note = plain(block(sent, "paragraph")["text"])
    assert f"із записами: {expected['days_with_entries']}" in note
    assert expected["days_with_entries"] == 3


def test_week_uses_the_kyiv_today_it_is_given(diary_day, make_bot, telegram):
    sent = ask(make_bot, telegram, "/week", today=TODAY - timedelta(days=1))

    assert rows(sent)[-2][0] == "Сб 12.12"


# --- 4. empty day --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "line"),
    [
        ("/today", "Сьогодні, 13.12.2026: записів ще немає."),
        ("/week", "Тиждень 07.12–13.12.2026: записів немає."),
    ],
)
def test_an_empty_day_or_week_is_a_text_line_not_an_empty_table(
    conn, make_bot, telegram, command, line
):
    sent = ask(make_bot, telegram, command)

    assert kinds(sent) == ["paragraph"]
    assert plain(block(sent, "paragraph")["text"]) == line


def test_no_database_file_yet_is_a_text_line_and_creates_nothing(make_bot, telegram, tmp_db):
    sent = ask(make_bot, telegram, "/today")

    assert kinds(sent) == ["paragraph"]
    assert not tmp_db.exists()


# --- 5. env checks -------------------------------------------------------------------------


@pytest.fixture
def good_env(monkeypatch):
    monkeypatch.setenv(bot.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(bot.CHAT_ID_ENV, str(OWNER))


def run_main_expecting_exit(monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.setattr(bot.Bot, "run", lambda self: pytest.fail("must not run"))
    with pytest.raises(SystemExit) as exit_info:
        bot.main()
    captured = capsys.readouterr()
    assert captured.out == ""
    return exit_info.value.code, captured.err


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *(
            (bot.TOKEN_ENV, value)
            for value in [
                None, "", "   ", "not-a-token", "123:short", f"«{TOKEN}»", "abc:" + "x" * 35
            ]
        ),
        *(
            (bot.CHAT_ID_ENV, value)
            for value in [None, "", "abc", "12.5", "0", "1e5", "42 43", "-100123", "-5"]
        ),
    ],
)  # fmt: skip
def test_a_missing_or_invalid_env_var_exits_2_without_printing_it(
    good_env, monkeypatch, capsys, name, value
):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)

    code, err = run_main_expecting_exit(monkeypatch, capsys)

    assert code == 2
    assert name in err
    if value and value.strip() and value.strip() != "0":
        assert value.strip() not in err.replace(name, "")
    assert SECRET not in err


def test_valid_env_is_accepted_with_whitespace_trimmed(monkeypatch):
    monkeypatch.setenv(bot.TOKEN_ENV, f" {TOKEN}\n")
    monkeypatch.setenv(bot.CHAT_ID_ENV, f" {OWNER} ")

    assert bot.load_token() == TOKEN
    assert bot.load_chat_id() == OWNER


def test_a_group_chat_id_is_rejected_because_every_member_could_read_the_diary(
    good_env, monkeypatch, capsys
):
    """Negative ids are groups and channels; `handle` checks only the chat, so only the
    owner's private chat (a positive id) is accepted (PR #12 review)."""
    monkeypatch.setenv(bot.CHAT_ID_ENV, "-1001234567890")

    code, err = run_main_expecting_exit(monkeypatch, capsys)

    assert code == 2
    assert bot.CHAT_ID_ENV in err and "private chat" in err
    assert "1234567890" not in err


def test_main_starts_the_bot_with_a_valid_env(
    good_env, monkeypatch, tmp_db, restore_http_log_levels
):
    started = []
    monkeypatch.setattr(bot.Bot, "run", lambda self: started.append(self))

    bot.main()

    (made,) = started
    assert made.chat_id == OWNER and made.db_path == tmp_db


def test_sigterm_stops_the_bot_cleanly_closing_the_client(
    good_env, monkeypatch, tmp_db, restore_http_log_levels, caplog
):
    """In the container the bot is PID 1, and PID 1 ignores a signal with default handling, so
    without a handler `docker compose stop` waits 10 s and SIGKILLs it (exit 137) and
    `api.close()` never runs (PR #12 review, round 2). The handler is called here directly,
    from inside `run()` as a real signal would be: the default SIGTERM would kill pytest."""
    caplog.set_level(logging.INFO, logger="calories_mcp.bot")
    previous = signal.getsignal(signal.SIGTERM)
    closed = []
    monkeypatch.setattr(bot.TelegramApi, "close", lambda self: closed.append(self))

    def run(self):
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler), f"no SIGTERM handler installed: {handler!r}"
        handler(signal.SIGTERM, None)  # what the signal does in the blocking long poll
        pytest.fail("the handler must interrupt run()")

    monkeypatch.setattr(bot.Bot, "run", run)
    try:
        bot.main()  # returns normally: exit code 0
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert len(closed) == 1
    stops = [r.getMessage() for r in caplog.records if "stopped" in r.getMessage()]
    assert stops == [f"{bot.PROG} stopped (SIGTERM)"]


# --- 6. the token never reaches a log ------------------------------------------------------


def test_the_token_is_never_logged(
    diary_day, make_bot, telegram, caplog, capsys, restore_http_log_levels
):
    caplog.set_level(logging.DEBUG)
    bot.quiet_http_logs()  # what `main` does right after the logging setup
    made = make_bot()
    made.start()
    telegram.updates.append([message(1, "/today"), message(2, "/week")])
    made.step()  # a poll and two sends
    telegram.fail["getUpdates"] = httpx2.ConnectError(f"cannot reach {API_URL_WITH_TOKEN}")
    made.step()
    telegram.fail["getUpdates"] = httpx2.ReadTimeout(f"timeout {API_URL_WITH_TOKEN}")
    made.step()
    telegram.fail["getUpdates"] = httpx2.Response(502, text=f"bad gateway {TOKEN}")
    made.step()
    telegram.fail["getUpdates"] = httpx2.Response(200, text="<html>not json</html>")
    made.step()
    telegram.fail["sendRichMessage"] = httpx2.ConnectError(f"down {API_URL_WITH_TOKEN}")
    telegram.fail.pop("getUpdates")
    telegram.updates.append([message(3, "/today")])
    made.step()
    telegram.fail["getUpdates"] = CONFLICT
    made.step()
    telegram.fail["getUpdates"] = httpx2.Response(
        401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
    )
    with pytest.raises(SystemExit) as exit_info:
        made.step()

    assert exit_info.value.code == 1
    assert len(telegram.sent()) == 3
    records = caplog.text
    captured = capsys.readouterr()
    assert "ConnectError" in records and "HTTP 502" in records and "409" in records
    assert "401" in records and bot.TOKEN_ENV in records
    for text in (records, captured.err, captured.out):
        assert TOKEN not in text
        assert SECRET not in text
        assert "api.telegram.org" not in text


def test_without_quieting_httpx2_would_log_the_token(make_bot, telegram, caplog):
    """The check above means something: httpx2 itself logs the URL with the token."""
    made = make_bot()
    caplog.set_level(logging.DEBUG, logger="httpx2")

    made.poll()

    assert SECRET in caplog.text


def test_errors_back_off_and_do_not_stop_the_loop(make_bot, telegram):
    made = make_bot()
    telegram.fail["getUpdates"] = httpx2.ConnectError("x")
    made.step()
    telegram.fail["getUpdates"] = httpx2.Response(
        429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 7}}
    )
    made.step()
    telegram.fail["getUpdates"] = CONFLICT
    made.step()

    assert made.sleeps == [bot.BACKOFF_S, 7.0, bot.CONFLICT_BACKOFF_S]


class UnreadablePath(type(Path())):
    """A path whose `is_file` fails as on a /data with the wrong owner or mode (Python 3.12
    ignores only ENOENT, ENOTDIR, EBADF and ELOOP there)."""

    def is_file(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")


def test_an_unreadable_data_dir_gets_the_could_not_read_reply_and_the_loop_goes_on(
    diary_day, make_bot, telegram, tmp_db, caplog
):
    made = make_bot()
    made.db_path = UnreadablePath(tmp_db)
    telegram.updates.append([message(5, "/today")])

    made.step()
    telegram.updates.append([message(6, "привіт")])
    made.step()

    first, second = telegram.sent()
    assert kinds(first) == ["paragraph"]
    assert plain(block(first, "paragraph")["text"]) == bot.READ_FAILED
    assert plain(block(second, "paragraph")["text"]) == bot.HELP
    assert "PermissionError" in caplog.text and "Permission denied" not in caplog.text
    assert made.offset == 7
    assert made.sleeps == []


def test_an_unexpected_handler_error_is_logged_by_type_and_the_loop_goes_on(
    diary_day, make_bot, telegram, caplog, monkeypatch
):
    def broken(conn, day):
        raise RuntimeError(f"detail with {TOKEN}")

    description, _, blocks = bot.HANDLERS["today"]
    monkeypatch.setitem(bot.HANDLERS, "today", (description, broken, blocks))
    made = make_bot()
    telegram.updates.append([message(20, "/today"), message(21, "/week")])

    made.step()  # must not raise
    made.step()

    assert made.offset == 22
    polls = [body for method, body in telegram.calls if method == "getUpdates"]
    assert polls[1]["offset"] == 22
    (sent,) = telegram.sent()  # /week, after the failed /today, is still answered
    assert plain(block(sent, "heading")["text"]).startswith("Тиждень")
    assert "RuntimeError" in caplog.text
    assert "detail" not in caplog.text and SECRET not in caplog.text


def test_a_failed_send_still_advances_the_offset(diary_day, make_bot, telegram):
    made = make_bot()
    telegram.fail["sendRichMessage"] = httpx2.Response(
        400, json={"ok": False, "error_code": 400, "description": "Bad Request"}
    )
    telegram.updates.append([message(9, "/today")])

    made.step()

    assert made.offset == 10
    assert made.sleeps == []


# --- 7. never writes to the database --------------------------------------------------------


def test_the_bot_connection_is_read_only(diary_day, make_bot):
    made = make_bot()

    with closing(made.connect()) as conn, pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM entries")


def test_commands_leave_the_database_unchanged(diary_day, make_bot, telegram, tmp_db):
    diary_day.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = tmp_db.read_bytes()
    count = diary_day.execute("SELECT count(*) FROM entries").fetchone()[0]

    for update_id, text in enumerate(["/today", "/week", "привіт"], 1):
        telegram.updates.append([message(update_id, text)])
        make_bot().poll()

    assert tmp_db.read_bytes() == before
    assert diary_day.execute("SELECT count(*) FROM entries").fetchone()[0] == count
    assert diary_day.execute("PRAGMA user_version").fetchone()[0] > 0


def test_new_entries_show_on_the_next_command(conn, make_bot, telegram):
    """A fresh connection per command: an entry logged after the bot started is shown."""
    made = make_bot()
    telegram.updates.append([message(1, "/today")])
    made.poll()
    food = save_food(conn, name="Банан", kcal=89.0, protein=1.1, fat=0.3, carbs=22.8)["id"]
    log(conn, {"food_id": food, "grams": 120}, now=NOW)
    telegram.updates.append([message(2, "/today")])
    made.poll()

    first, second = telegram.sent()
    assert kinds(first) == ["paragraph"]
    assert rows(second)[1][0] == "Банан"
