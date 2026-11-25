"""Builders for multi-trader engine tests."""

import random
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal as D
from typing import Any

from engine_helpers import AAA, BBB, bar, cost_config, fx_series, weekdays

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.costs import CostConfig
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_types import EngineTrader, MultiResult
from tradingbot.domain.market import Bar, FxRate, Instrument
from tradingbot.risk import RiskConfig
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio

CCC = Instrument("CCC", "SE0000108656", "XSTO", "SEK")
DDD = Instrument("DDD", "DE0007164600", "XETR", "EUR")
ALL = [AAA, BBB, CCC, DDD]


def limits(**over: str) -> RiskConfig:
    """Permissive unless overridden."""
    names = ("trader_max_drawdown", "system_max_drawdown", "max_symbol_weight",
             "max_symbol_capital_share", "max_cost_share", "max_order_share")  # fmt: skip
    return RiskConfig(**{n: D(over.get(n, "1")) for n in names})  # type: ignore[arg-type]


class Script:
    """Targets by day: the latest entry on or before the decision day."""

    name = "script"
    version = "1"

    def __init__(self, plan: Mapping[date, Mapping[str, str]]) -> None:
        self._plan = {d: TargetPortfolio({s: D(w) for s, w in t.items()}) for d, t in plan.items()}
        self.calls: list[date] = []

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        self.calls.append(as_of)
        return self._plan[max(d for d in self._plan if d <= as_of)]


class Func:
    name = "func"
    version = "1"

    def __init__(self, f: Callable[[date], dict[str, D]]) -> None:
        self._f = f

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        return TargetPortfolio(self._f(as_of))


def trader(
    tid: str,
    plan: Mapping[date, Mapping[str, str]],
    share: str,
    symbols: Sequence[str],
    schedule: Schedule = Schedule.DAILY,
    changes: Mapping[date, str] | None = None,
) -> EngineTrader:
    later = tuple((d, D(s)) for d, s in (changes or {}).items())
    return EngineTrader(tid, Script(plan), tuple(symbols), schedule, D(share), later)


def series(
    days: Sequence[date],
    prices: Sequence[str | tuple[str, str] | None],
) -> list[Bar]:
    """One entry per day: a price, (open, close), or None for a missing bar."""
    out = []
    for d, p in zip(days, prices, strict=True):
        if p is not None:
            out.append(bar(d, p) if isinstance(p, str) else bar(d, *p))
    return out


def run(
    traders: Sequence[EngineTrader],
    days: Sequence[date],
    bars: Mapping[str, Sequence[Bar]],
    *,
    capital: str = "100000",
    risk: RiskConfig | None = None,
    costs: CostConfig | None = None,
    actions: Mapping[str, CorporateActions] | None = None,
    fx: Sequence[FxRate] | None = None,
) -> MultiResult:
    by_symbol = {i.symbol: i for i in ALL}
    return run_multi_backtest(
        traders=traders,
        risk_config=risk or limits(),
        run_id="r",
        instruments=[by_symbol[s] for s in bars],
        bars=bars,
        fx_rates=fx if fx is not None else fx_series(list(days), "10"),
        sessions=days,
        start=days[0],
        end=days[-1],
        initial_cash_sek=D(capital),
        cost_config=costs or cost_config(),
        corporate_actions=actions,
    )


def market(seed: int, n_days: int = 260, drift: int = 0) -> dict[str, Any]:
    """Random prices and FX with gaps, missing bars, dividends and splits (exact ratios)."""
    r = random.Random(seed)
    days = weekdays(date(2023, 1, 2), date(2024, 12, 31))[:n_days]
    bars: dict[str, list[Bar]] = {}
    actions: dict[str, CorporateActions] = {}
    for inst in ALL:
        price, out = D(r.randint(20, 400)), []
        dividends, splits = [], []
        for i, d in enumerate(days):
            if i and r.random() < 0.02:
                ratio = r.choice([D(2), D(5), D("0.5"), D("1.5"), D("0.1")])
                splits.append(Split(inst.symbol, d, ratio))
                price = max(D("0.50"), price / ratio)
            elif i and r.random() < 0.02:
                dividends.append(
                    Dividend(inst.symbol, d, (price / 50).quantize(D("0.0001")) + D("0.0001"))
                )
            open_ = (price * D(r.randint(970, 1030)) / 1000).quantize(D("0.01"))
            price = (price * D(r.randint(960, 1042) + drift) / 1000).quantize(D("0.01"))
            price = max(D("0.50"), price)
            if i == 0 or r.random() > 0.08:
                out.append(bar(d, str(max(D("0.50"), open_)), str(price)))
        bars[inst.symbol] = out
        actions[inst.symbol] = CorporateActions(tuple(dividends), tuple(splits))
    fx = [
        FxRate("EUR", "SEK", d, D(r.randint(100000, 120000)) / 10000)
        for i, d in enumerate(days)
        if i == 0 or i % 5 == 0 or r.random() > 0.1
    ]
    return dict(
        instruments=ALL,
        bars=bars,
        fx_rates=fx,
        sessions=days,
        start=days[0],
        end=days[-1],
        corporate_actions=actions,
        cost_config=cost_config("7"),
    )
