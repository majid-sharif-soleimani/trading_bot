from datetime import UTC, date, datetime

import pytest

from tradingbot.data.calendars import (
    CalendarError,
    is_trading_day,
    next_trading_day,
    previous_trading_day,
    session_close,
    session_open,
    trading_days,
)


@pytest.mark.parametrize(
    "day",
    [
        date(2025, 1, 1),  # New Year's Day
        date(2025, 1, 6),  # Epiphany
        date(2025, 4, 18),  # Good Friday
        date(2025, 4, 21),  # Easter Monday
        date(2025, 5, 29),  # Ascension
        date(2025, 6, 6),  # National Day (Friday)
        date(2025, 6, 20),  # Midsummer Eve
        date(2025, 12, 24),  # Christmas Eve
        date(2025, 12, 31),  # New Year's Eve
        date(2025, 6, 21),  # Saturday
        date(2025, 6, 22),  # Sunday
    ],
)
def test_xsto_closed(day: date) -> None:
    assert not is_trading_day("XSTO", day)


def test_xsto_open_on_ordinary_day() -> None:
    assert is_trading_day("XSTO", date(2025, 6, 19))


def test_midsummer_eve_differs_between_stockholm_and_xetra() -> None:
    assert not is_trading_day("XSTO", date(2025, 6, 20))
    assert is_trading_day("XETR", date(2025, 6, 20))


def test_uk_holidays() -> None:
    assert not is_trading_day("XLON", date(2025, 5, 26))  # late-May bank holiday
    assert not is_trading_day("XLON", date(2025, 12, 26))  # Boxing Day
    assert is_trading_day("XSTO", date(2025, 5, 26))


def test_trading_days_inclusive_ascending() -> None:
    days = trading_days("XSTO", date(2025, 6, 18), date(2025, 6, 24))
    assert days == [date(2025, 6, 18), date(2025, 6, 19), date(2025, 6, 23), date(2025, 6, 24)]
    assert all(type(d) is date for d in days)


def test_trading_days_single_day_range() -> None:
    assert trading_days("XSTO", date(2025, 6, 19), date(2025, 6, 19)) == [date(2025, 6, 19)]
    assert trading_days("XSTO", date(2025, 6, 20), date(2025, 6, 20)) == []


def test_start_after_end_raises() -> None:
    with pytest.raises(CalendarError, match="after end"):
        trading_days("XSTO", date(2025, 6, 24), date(2025, 6, 18))


def test_unknown_mic_raises() -> None:
    with pytest.raises(CalendarError, match="unsupported exchange"):
        trading_days("XXXX", date(2025, 6, 18), date(2025, 6, 24))
    with pytest.raises(CalendarError, match="unsupported exchange"):
        is_trading_day("NYSE", date(2025, 6, 18))


def test_out_of_bounds_raises() -> None:
    with pytest.raises(CalendarError, match="outside"):
        trading_days("XSTO", date(1990, 1, 1), date(1990, 2, 1))
    with pytest.raises(CalendarError, match="outside"):
        is_trading_day("XSTO", date(2100, 1, 1))
    with pytest.raises(CalendarError, match="outside"):
        trading_days("XSTO", date(2025, 1, 1), date(2100, 1, 1))


def test_session_close_utc_across_dst_switch() -> None:
    # Stockholm closes 17:30 local: UTC+1 before the March 2025 DST switch (30 Mar), UTC+2 after.
    before = session_close("XSTO", date(2025, 3, 28))
    after = session_close("XSTO", date(2025, 3, 31))
    assert before == datetime(2025, 3, 28, 16, 30, tzinfo=UTC)
    assert after == datetime(2025, 3, 31, 15, 30, tzinfo=UTC)
    assert before.utcoffset() is not None
    assert before.tzinfo is UTC


def test_session_open() -> None:
    assert session_open("XSTO", date(2025, 6, 19)) == datetime(2025, 6, 19, 7, 0, tzinfo=UTC)


def test_early_close_xlon_christmas_eve() -> None:
    assert session_close("XLON", date(2025, 12, 24)) == datetime(2025, 12, 24, 12, 30, tzinfo=UTC)
    assert session_close("XLON", date(2025, 12, 23)) == datetime(2025, 12, 23, 16, 30, tzinfo=UTC)


def test_session_close_non_trading_day_raises() -> None:
    with pytest.raises(CalendarError, match="not a trading day"):
        session_close("XSTO", date(2025, 6, 20))
    with pytest.raises(CalendarError, match="not a trading day"):
        session_open("XSTO", date(2025, 6, 21))


def test_previous_and_next_trading_day() -> None:
    assert previous_trading_day("XSTO", date(2025, 6, 23)) == date(2025, 6, 19)  # skips Midsummer
    assert previous_trading_day("XSTO", date(2025, 6, 21)) == date(2025, 6, 19)  # from a Saturday
    assert next_trading_day("XSTO", date(2025, 6, 19)) == date(2025, 6, 23)
    assert next_trading_day("XSTO", date(2025, 6, 20)) == date(2025, 6, 23)


def test_xsto_half_day_maundy_thursday() -> None:
    assert session_open("XSTO", date(2025, 4, 17)) == datetime(2025, 4, 17, 7, 0, tzinfo=UTC)
    assert session_close("XSTO", date(2025, 4, 17)) == datetime(2025, 4, 17, 11, 0, tzinfo=UTC)


@pytest.mark.parametrize("mic", ["XSTO", "XETR", "XLON", "XAMS", "XPAR", "XSWX"])
def test_all_supported_mics_basic(mic: str) -> None:
    day = date(2025, 6, 19)
    assert is_trading_day(mic, day)
    assert not is_trading_day(mic, date(2025, 6, 21))  # Saturday
    assert session_close(mic, day) == datetime(2025, 6, 19, 15, 30, tzinfo=UTC)


def test_previous_next_across_year_boundary() -> None:
    assert previous_trading_day("XSTO", date(2026, 1, 2)) == date(2025, 12, 30)
    assert next_trading_day("XSTO", date(2025, 12, 30)) == date(2026, 1, 2)


def test_previous_before_first_session_raises() -> None:
    with pytest.raises(CalendarError, match="outside"):
        previous_trading_day("XSTO", date(2004, 1, 1))
