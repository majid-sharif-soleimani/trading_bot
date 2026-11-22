"""In-memory FX lookup: SEK per unit of a currency, latest fixing on or before a day."""

from bisect import bisect_right
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from tradingbot.domain.market import FxRate

BASE_CURRENCY = "SEK"
MAX_STALE_DAYS = 7
_ONE = Decimal(1)


class FxQuote(NamedTuple):
    rate: Decimal
    fixing_day: date


class FxTable:
    """Rates quoted as SEK per 1 unit (`FxRate.quote == "SEK"`)."""

    def __init__(self, rates: Iterable[FxRate]) -> None:
        by_ccy: dict[str, dict[date, Decimal]] = {}
        for r in rates:
            if r.quote != BASE_CURRENCY:
                raise ValueError(f"FX rate must be quoted in {BASE_CURRENCY}, got {r.quote}")
            days = by_ccy.setdefault(r.base, {})
            if r.day in days:
                raise ValueError(f"duplicate FX fixing for {r.base} on {r.day}")
            days[r.day] = r.rate
        self._days = {c: sorted(d) for c, d in by_ccy.items()}
        self._rates = by_ccy

    def rate_on(self, currency: str, day: date) -> FxQuote:
        """Latest fixing on or before `day`; raises if missing or older than 7 days."""
        if currency == BASE_CURRENCY:
            return FxQuote(_ONE, day)
        days = self._days.get(currency, [])
        i = bisect_right(days, day)
        if i == 0:
            raise ValueError(f"no {currency} fixing on or before {day}")
        fixing = days[i - 1]
        if (day - fixing).days > MAX_STALE_DAYS:
            raise ValueError(f"{currency} fixing for {day} is stale (latest {fixing})")
        return FxQuote(self._rates[currency][fixing], fixing)

    def view(self, as_of: date) -> "FxTable":
        """A table that cannot see fixings after `as_of` (used on the decision path)."""
        return FxTable(
            FxRate(c, BASE_CURRENCY, d, self._rates[c][d])
            for c, days in self._days.items()
            for d in days
            if d <= as_of
        )
