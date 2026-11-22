"""Synthetic universe for run, report and CLI tests."""

from datetime import date
from decimal import Decimal

from engine_helpers import AAA, BBB, bar, weekdays

from tradingbot.backtest.corporate_actions import CorporateActions
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.domain.market import FxRate, Instrument

BENCH = Instrument("BCH", "IE00B4L5Y983", "XETR", "EUR")
START = date(2011, 1, 3)


def synthetic_inputs() -> BacktestInputs:
    days = weekdays(START, date(2012, 3, 30))
    bars = {}
    for k, inst in enumerate((AAA, BBB, BENCH)):
        # Deterministic zig-zag with a drift; the three series differ in slope and period.
        bars[inst.symbol] = [
            bar(d, str(Decimal(100) + i * (k + 1) // 4 + ((i * (k + 3)) % 17) - 8))
            for i, d in enumerate(days)
        ]
    fx = [FxRate("EUR", "SEK", d, Decimal("11") + Decimal(i % 5) / 10) for i, d in enumerate(days)]
    return BacktestInputs(
        (AAA, BBB, BENCH),
        bars,
        tuple(fx),
        tuple(days),
        {s: CorporateActions() for s in bars},
        days[-1],
        "2012-03-30:bars=test:abc123",
    )
