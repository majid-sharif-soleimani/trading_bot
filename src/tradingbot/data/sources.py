"""Price and FX source protocols."""

from datetime import date
from typing import Protocol

from tradingbot.domain.market import Bar, FxRate


class DataSourceError(Exception):
    """A data source could not deliver data (HTTP, JSON or provider error)."""


class PriceSourceError(DataSourceError):
    """A price source could not deliver data."""


class FxSourceError(DataSourceError):
    """An FX source could not deliver data."""


class PriceSource(Protocol):
    def daily_bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        """Daily bars for `symbol`, dates inclusive, ascending, one per day.

        `Bar.close` and OHLC are raw (as traded); `adj_close` is adjusted for
        splits and dividends.
        """
        ...


class FxSource(Protocol):
    def daily_rates(self, base: str, quote: str, start: date, end: date) -> list[FxRate]:
        """Published daily rates (`quote` per one `base`), dates inclusive, ascending.

        Only days the source published are returned (no weekends or holidays).
        """
        ...
