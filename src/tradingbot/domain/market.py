"""Market data domain types: Instrument, Bar and FxRate.

Design: bars carry both the raw close (as traded, used for order sizing and
cash accounting) and the adjusted close (adjusted for splits and dividends,
used for returns and backtests). Open/high/low are raw. Prices and rates are
Decimal, never float.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_MIC_RE = re.compile(r"^[A-Z0-9]{4}$")


def isin_check_digit_ok(isin: str) -> bool:
    """Luhn check over the ISIN with letters expanded to numbers (A=10 ... Z=35)."""
    digits = "".join(str(int(c, 36)) for c in isin)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def validate_currency(code: str) -> str:
    if not _CURRENCY_RE.fullmatch(code):
        raise ValueError(f"invalid currency code: {code!r}")
    return code


@dataclass(frozen=True)
class Instrument:
    symbol: str
    isin: str
    exchange: str  # MIC code, e.g. XSTO
    currency: str

    def __post_init__(self) -> None:
        if not self.symbol.strip():
            raise ValueError("symbol must not be empty")
        if not _ISIN_RE.fullmatch(self.isin) or not isin_check_digit_ok(self.isin):
            raise ValueError(f"invalid ISIN: {self.isin!r}")
        if not _MIC_RE.fullmatch(self.exchange):
            raise ValueError(f"invalid exchange MIC: {self.exchange!r}")
        validate_currency(self.currency)


@dataclass(frozen=True)
class Bar:
    """Daily OHLCV bar; `adj_close` is adjusted for dividends and splits."""

    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    adj_close: Decimal
    volume: int

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close", "adj_close"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.low > self.high:
            raise ValueError("low must not exceed high")
        if not (self.low <= self.open <= self.high):
            raise ValueError("open must lie within [low, high]")
        if not (self.low <= self.close <= self.high):
            raise ValueError("close must lie within [low, high]")
        if self.volume < 0:
            raise ValueError("volume must not be negative")


@dataclass(frozen=True)
class FxRate:
    """Units of `quote` per one unit of `base` on `day`."""

    base: str
    quote: str
    day: date
    rate: Decimal

    def __post_init__(self) -> None:
        validate_currency(self.base)
        validate_currency(self.quote)
        if self.base == self.quote:
            raise ValueError("base and quote must differ")
        if self.rate <= 0:
            raise ValueError("rate must be positive")
