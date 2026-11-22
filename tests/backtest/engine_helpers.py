"""Shared builders for engine tests."""

from datetime import date, timedelta
from decimal import Decimal as D

from tradingbot.backtest.costs import CostConfig
from tradingbot.domain.market import Bar, FxRate, Instrument

AAA = Instrument("AAA", "SE0000108656", "XSTO", "SEK")
BBB = Instrument("BBB", "DE0007164600", "XETR", "EUR")


def cost_config(bps: str = "0") -> CostConfig:
    return CostConfig.model_validate(
        {
            "commission": {
                "XSTO": {"currency": "SEK", "rate": "0.0005", "minimum": "10.00"},
                "XETR": {
                    "currency": "EUR",
                    "rate": "0.0005",
                    "minimum": "3.00",
                    "max_rate": "0.01",
                },
            },
            "slippage": {"default_bps": bps},
            "fx": {"rate": "0.00002", "minimum_sek": "20.00"},
        }
    )


def weekdays(start: date, end: date) -> list[date]:
    out = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def bar(day: date, open_: str, close: str | None = None, adj: str | None = None) -> Bar:
    o = D(open_)
    c = D(close) if close is not None else o
    return Bar(day, o, max(o, c), min(o, c), c, D(adj) if adj is not None else c, 1000)


def flat_bars(days: list[date], price: str) -> list[Bar]:
    return [bar(d, price) for d in days]


def fx_series(days: list[date], rate: str, ccy: str = "EUR") -> list[FxRate]:
    return [FxRate(ccy, "SEK", d, D(rate)) for d in days]
