"""Helpers for the ledger recording tests of the multi-trader backtest."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from typing import Any

from engine_helpers import flat_bars, fx_series, weekdays
from multi_helpers import ALL, run, series, trader

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.multi_pnl import MarketData
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.domain.market import FxRate
from tradingbot.ledger.posting import EntryDraft, LineDraft, Posting

DAYS = weekdays(date(2024, 1, 2), date(2024, 1, 5))  # Tue 2 Jan .. Fri 5 Jan
D0, D1, D2, D3 = DAYS
GOLDEN_FX = [*fx_series(DAYS[:2], "10"), *fx_series(DAYS[2:], "10.5")]
CROSS_FX = [*fx_series(DAYS[:2], "10"), *fx_series([D2], "10.55"), *fx_series([D3], "10.7302")]
GOLDEN_MARKET = MarketData(
    {
        "AAA": series(DAYS, ["100", "100", ("110", "112"), "1792"]),
        "BBB": flat_bars(DAYS, "50"),
    },
    GOLDEN_FX,
    {
        "AAA": CorporateActions(splits=(Split("AAA", D3, D("0.0625")),)),
        "BBB": CorporateActions(dividends=(Dividend("BBB", D2, D("0.4505")),)),
    },
)
CROSS_MARKET = MarketData(
    {"BBB": series(DAYS, ["10", "10", ("10.01", "10.03"), "80.24"])},
    CROSS_FX,
    {"BBB": CorporateActions(splits=(Split("BBB", D3, D("0.125")),))},
)
IDS = {inst.symbol: 11 + i for i, inst in enumerate(ALL)}


def golden() -> MultiResult:
    """Two traders, SEK + EUR, a crossing, a EUR dividend and a 1:16 split with cash in lieu.

    The weights of D2 equal the holdings, so nothing trades after the split.
    """
    return run(
        [
            trader("a", {D0: {"AAA": "0.8"}, D1: {"AAA": "0.4"}, D2: {"AAA": "0.4284"}}, "0.5",
                   ["AAA"]),
            trader("b", {D0: {"BBB": "0.5"}, D1: {"AAA": "0.5", "BBB": "0.5"},
                         D2: {"AAA": "0.5043", "BBB": "0.4897"}}, "0.3", ["AAA", "BBB"]),
        ],
        DAYS,
        GOLDEN_MARKET.bars,
        capital="100000.01",
        fx=GOLDEN_FX,
        actions=GOLDEN_MARKET.corporate_actions,
    )  # fmt: skip


def golden_cross() -> MultiResult:
    """Three traders: a sells 2 EUR shares to b and c internally, then a 1:8 split.

    The weights of D2 equal the holdings, so nothing trades after the split.
    """
    return run(
        [
            trader("a", {D0: {"BBB": "0.5"}, D1: {"BBB": "0.4546"}, D2: {"BBB": "0.4674"}}, "0.5",
                   ["BBB"]),
            trader("b", {D0: {}, D1: {"BBB": "0.05"}, D2: {"BBB": "0.053"}}, "0.25", ["BBB"]),
            trader("c", {D0: {}, D1: {"BBB": "0.05"}, D2: {"BBB": "0.053"}}, "0.25", ["BBB"]),
        ],
        DAYS,
        CROSS_MARKET.bars,
        capital="8000",
        fx=CROSS_FX,
        actions=CROSS_MARKET.corporate_actions,
    )  # fmt: skip


def market_of(data: Mapping[str, Any]) -> MarketData:
    """The market part of the `run_multi_backtest` arguments."""
    return MarketData(data["bars"], data["fx_rates"], data["corporate_actions"])


def check_rates(drafts: Iterable[EntryDraft], fixings: Sequence[FxRate]) -> int:
    """Every foreign line must use the latest fixing on or before its entry; returns how many."""
    n = 0
    for e in drafts:
        for line in (x for x in e.lines if x.currency != "SEK"):
            known = [f for f in fixings if f.base == line.currency and f.day <= e.entry_date]
            assert line.fx_rate_sek == max(known, key=lambda f: f.day).rate, (e, line)
            n += 1
    return n


def entries(postings: tuple[Posting, ...] | list[Posting]) -> list[EntryDraft]:
    return [e for p in postings for e in p.entries]


def shift(entry: EntryDraft, i: int, j: int, amount: str) -> EntryDraft:
    """Move `amount` SEK from line j to line i: still balanced and valid."""
    lines = list(entry.lines)
    for k, x in ((i, D(amount)), (j, -D(amount))):
        line: LineDraft = lines[k]
        lines[k] = replace(line, amount=line.amount + x, amount_sek=line.amount_sek + x)
    return replace(entry, lines=tuple(lines))
