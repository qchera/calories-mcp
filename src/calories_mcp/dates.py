"""Calendar dates in the owner's time zone: "today" is a Kyiv date, never a UTC one."""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from calories_mcp.errors import CaloriesError

KYIV = ZoneInfo("Europe/Kyiv")
# date.fromisoformat alone also accepts "20261213" and week dates like "2026-W50-1".
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def now_kyiv() -> datetime:
    """The current moment as an aware datetime in Europe/Kyiv."""
    return datetime.now(KYIV)


def today(now: datetime | None = None) -> date:
    """The Kyiv calendar date at `now` (an aware datetime; default: the current moment)."""
    if now is None:
        return now_kyiv().date()
    if now.tzinfo is None:
        raise ValueError("today() needs an aware datetime, got a naive one")
    return now.astimezone(KYIV).date()


def diary_stamp(moment: datetime) -> tuple[str, str]:
    """`(eaten_on, eaten_at)` for a diary entry at `moment`: the Kyiv date and Kyiv time.

    `moment` must be aware; a naive one raises ValueError (a programming error, not user input).
    Example: 2026-12-12 22:30 UTC -> ("2026-12-13", "2026-12-13T00:30:00+02:00").
    """
    if moment.tzinfo is None:
        raise ValueError("diary_stamp() needs an aware datetime, got a naive one")
    kyiv = moment.astimezone(KYIV)
    return kyiv.date().isoformat(), kyiv.isoformat(timespec="seconds")


def parse_date(value: str, now: datetime | None = None) -> date:
    """Parse "YYYY-MM-DD", "today" or "yesterday" (Kyiv dates) into a date."""
    text = value.strip().lower()
    if text == "today":
        return today(now)
    if text == "yesterday":
        return today(now) - timedelta(days=1)
    if _ISO_DATE.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass  # e.g. 2026-02-30
    raise CaloriesError(f'Invalid date "{value}": use YYYY-MM-DD, "today" or "yesterday"')
