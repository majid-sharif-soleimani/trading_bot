"""Exchange calendars: trading days and session open/close, keyed by ISO 10383 MIC.

Thin wrapper over `exchange_calendars`. The public API uses only `date` and
timezone-aware `datetime` (UTC); no pandas types leak out.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from functools import cache
from typing import Any

import exchange_calendars as xcals
import exchange_calendars.errors as xerrors
import pandas as pd

# Supported ISO 10383 MICs; each is also the exchange_calendars calendar name.
SUPPORTED_MICS: frozenset[str] = frozenset(
    {
        "XSTO",  # Nasdaq Stockholm
        "XETR",  # Xetra (Deutsche Boerse)
        "XLON",  # London Stock Exchange
        "XAMS",  # Euronext Amsterdam
        "XPAR",  # Euronext Paris
        "XSWX",  # SIX Swiss Exchange
    }
)

# Fixed calendar start so the lower bound is deterministic. The end is the library default
# (about one year ahead), frozen when a calendar is first built in the process.
_CALENDAR_START = "2005-01-01"


class CalendarError(ValueError):
    """Unknown exchange, invalid range, date outside calendar bounds or non-trading day."""


@cache
def _calendar(exchange: str) -> Any:
    if exchange not in SUPPORTED_MICS:
        raise CalendarError(
            f"unsupported exchange MIC {exchange!r}; supported: {sorted(SUPPORTED_MICS)}"
        )
    return xcals.get_calendar(exchange, start=_CALENDAR_START)


_BOUNDS_ERRORS = (xerrors.DateOutOfBounds, xerrors.RequestedSessionOutOfBounds)


def _check_bounds(cal: Any, exchange: str, *days: date) -> None:
    first: date = cal.first_session.date()
    last: date = cal.last_session.date()
    for day in days:
        if not first <= day <= last:
            raise CalendarError(f"{day} is outside the {exchange} calendar bounds {first}..{last}")


def trading_days(exchange: str, start: date, end: date) -> list[date]:
    """Trading days in [start, end], inclusive and ascending."""
    if start > end:
        raise CalendarError(f"start {start} is after end {end}")
    cal = _calendar(exchange)
    _check_bounds(cal, exchange, start, end)
    sessions = cal.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
    return [ts.date() for ts in sessions]


def is_trading_day(exchange: str, day: date) -> bool:
    cal = _calendar(exchange)
    _check_bounds(cal, exchange, day)
    return bool(cal.is_session(pd.Timestamp(day)))


def _require_session(exchange: str, day: date) -> Any:
    cal = _calendar(exchange)
    _check_bounds(cal, exchange, day)
    if not cal.is_session(pd.Timestamp(day)):
        raise CalendarError(f"{day} is not a trading day on {exchange}")
    return cal


def session_open(exchange: str, day: date) -> datetime:
    """Session open as a timezone-aware UTC datetime. Raises if `day` is not a trading day."""
    cal = _require_session(exchange, day)
    return _to_utc(cal.session_open(pd.Timestamp(day)))


def session_close(exchange: str, day: date) -> datetime:
    """Session close as a timezone-aware UTC datetime (reflects early closes).

    Raises if `day` is not a trading day.
    """
    cal = _require_session(exchange, day)
    return _to_utc(cal.session_close(pd.Timestamp(day)))


def _to_utc(ts: Any) -> datetime:
    result: datetime = ts.to_pydatetime().astimezone(UTC)
    return result


def previous_trading_day(exchange: str, day: date) -> date:
    """Latest trading day strictly before `day` (`day` itself need not be a trading day)."""
    cal = _calendar(exchange)
    _check_bounds(cal, exchange, day)
    try:
        prev = cal.date_to_session(pd.Timestamp(day), direction="previous")
        if prev.date() == day:
            prev = cal.previous_session(prev)
    except _BOUNDS_ERRORS as exc:
        raise CalendarError(f"no trading day before {day} on {exchange}") from exc
    result: date = prev.date()
    return result


def next_trading_day(exchange: str, day: date) -> date:
    """Earliest trading day strictly after `day` (`day` itself need not be a trading day)."""
    cal = _calendar(exchange)
    _check_bounds(cal, exchange, day)
    try:
        nxt = cal.date_to_session(pd.Timestamp(day), direction="next")
        if nxt.date() == day:
            nxt = cal.next_session(nxt)
    except _BOUNDS_ERRORS as exc:
        raise CalendarError(f"no trading day after {day} on {exchange}") from exc
    result: date = nxt.date()
    return result
