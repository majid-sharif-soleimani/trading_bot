"""Price source protocol for daily bars."""

from datetime import date
from typing import Protocol

from tradingbot.domain.market import Bar


class PriceSourceError(Exception):
    """A price source could not deliver data (HTTP, JSON or provider error)."""


class PriceSource(Protocol):
    def daily_bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        """Daily bars for `symbol`, dates inclusive, ascending, one per day.

        `Bar.close` and OHLC are raw (as traded); `adj_close` is adjusted for
        splits and dividends.
        """
        ...
