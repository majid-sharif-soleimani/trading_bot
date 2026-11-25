"""Nothing after session D may change the results up to and including D."""

from datetime import date, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from multi_helpers import ALL, limits, market

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_types import EngineTrader, MultiResult
from tradingbot.domain.market import Bar, FxRate
from tradingbot.strategies.registry import build_strategy

SYMBOLS = tuple(i.symbol for i in ALL)


def simulate(data: dict[str, Any], known: date | None = None) -> MultiResult:
    """`known`: share changes after this day do not exist yet."""
    days = data["sessions"]
    shares = {"bh": "0.1 0.4 0", "mom": "0.4 0.1 0.5", "trend": "0.3 0.4 0.5"}

    def trader(tid: str, name: str, schedule: Schedule, share: str, **params: Any) -> EngineTrader:
        dated = zip((days[20], days[31], days[46]), shares[tid].split(), strict=True)
        changes = tuple((d, D(s)) for d, s in dated if known is None or d <= known)
        strategy = build_strategy(name, params, SYMBOLS)
        return EngineTrader(tid, strategy, SYMBOLS, schedule, D(share), changes)

    return run_multi_backtest(
        traders=[
            trader("bh", "buy_and_hold", Schedule.WEEKLY, "0.3"),
            trader("mom", "momentum", Schedule.DAILY, "0.3", lookback=5, top_n=2),
            trader("trend", "trend", Schedule.DAILY, "0.3", window=5),
        ],
        risk_config=limits(
            trader_max_drawdown="0.25", max_symbol_capital_share="0.3", max_cost_share="0.005"
        ),
        run_id="r",
        initial_cash_sek=D("100000.00"),
        **data,
    )


def perturbed(data: dict[str, Any], cut: date) -> dict[str, Any]:
    """Other prices, missing bars, fixings and corporate actions after `cut`."""

    def bars(series: list[Bar]) -> list[Bar]:
        out = [b for b in series if b.day <= cut]
        for i, b in enumerate(b for b in series if b.day > cut):
            o, c = b.open * 2, b.close * (3 if i % 2 else 2)
            if i % 5 != 1:  # some bars disappear
                out.append(Bar(b.day, o, max(o, c), min(o, c), c, c * 2, b.volume))
        return out

    later = [d for d in data["sessions"] if d > cut]

    def actions(symbol: str, a: CorporateActions) -> CorporateActions:
        return CorporateActions(
            (*(d for d in a.dividends if d.ex_date <= cut), Dividend(symbol, later[0], D("1.5"))),
            (*(s for s in a.splits if s.day <= cut), Split(symbol, later[1], D(4))),
        )

    return data | {
        "bars": {s: bars(series) for s, series in data["bars"].items()},
        "fx_rates": [
            r if r.day <= cut else FxRate(r.base, r.quote, r.day, r.rate * 2)
            for r in data["fx_rates"]
        ],
        "corporate_actions": {s: actions(s, a) for s, a in data["corporate_actions"].items()},
    }


def until(r: MultiResult, cut: date) -> tuple[object, ...]:
    return (
        [p for p in r.equity_curve if p.session <= cut],
        {t: [p for p in ps if p.session <= cut] for t, ps in r.trader_equity.items()},
        [f for f in r.fills if f.session <= cut],
        [f for f in r.trader_fills if f.session <= cut],
        [e for e in r.cash_events if e.event.session <= cut],
        [n for n in r.order_notes if n.note.session <= cut],
        [d for d in r.decisions if d.decision.as_of <= cut],
        [x for x in r.risk_runs if x.decision_date <= cut],
        [x for x in r.transfers if x.session <= cut],
        {t: d for t, d in r.trips.traders.items() if d <= cut},
    )


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("cut", [10, 30, 45, 46, 70])
def test_the_future_never_changes_the_past(seed: int, cut: int) -> None:
    data = market(2000 + seed, 80)
    day = data["sessions"][cut]
    base, other = simulate(data), simulate(perturbed(data, day), day)
    assert until(base, day) == until(other, day)
    assert len(until(base, day)[2]) > 3  # type: ignore[arg-type]
    # the perturbation bites on the very next session
    after = day + timedelta(days=7)
    assert until(base, after) != until(other, after)
