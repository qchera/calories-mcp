"""Kyiv dates: "today" follows Europe/Kyiv, not UTC."""

from datetime import UTC, date, datetime

import pytest

from calories_mcp.dates import KYIV, now_kyiv, parse_date, today
from calories_mcp.errors import CaloriesError


def test_half_past_midnight_in_kyiv_is_already_the_next_day():
    now = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)  # 00:30 on 13.12 in Kyiv (UTC+2)

    assert now.date() == date(2026, 12, 12)
    assert today(now) == date(2026, 12, 13)


def test_dst_switch_morning():
    # Clocks go 03:00 -> 04:00 on 29.03.2026; 03:30 doesn't exist, zoneinfo reads it as UTC+2.
    kyiv = datetime(2026, 3, 29, 3, 30, tzinfo=KYIV)

    assert today(kyiv) == date(2026, 3, 29)
    assert today(datetime(2026, 3, 28, 22, 30, tzinfo=UTC)) == date(2026, 3, 29)  # 00:30 EET
    assert today(datetime(2026, 3, 29, 21, 30, tzinfo=UTC)) == date(2026, 3, 30)  # 00:30 EEST


def test_today_rejects_naive_datetimes():
    with pytest.raises(ValueError):
        today(datetime(2026, 12, 13, 0, 30))


def test_now_kyiv_is_aware_and_in_kyiv():
    assert now_kyiv().tzinfo is KYIV
    assert today() == now_kyiv().date()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-12-01", date(2026, 12, 1)),
        (" today ", date(2026, 12, 13)),
        ("Today", date(2026, 12, 13)),
        ("yesterday", date(2026, 12, 12)),
    ],
)
def test_parse_date(text, expected):
    now = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)
    assert parse_date(text, now) == expected


@pytest.mark.parametrize("text", ["", "tomorrow", "2026-02-30", "20261213", "13.12.2026", "x"])
def test_parse_date_rejects_bad_input(text):
    with pytest.raises(CaloriesError, match="YYYY-MM-DD"):
        parse_date(text)
