"""Seeded random multi-trader runs: invariants, determinism, and replay of the results."""

import random
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal as D
from functools import cache
from typing import Any

import pytest
from multi_helpers import ALL, Func, limits, market

from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_types import EngineTrader, MultiResult
from tradingbot.coordinator import TraderPart
from tradingbot.domain.side import Side
from tradingbot.risk import RiskAction, RiskRule

SYMBOLS = [i.symbol for i in ALL]
CURRENCY = {i.symbol: i.currency for i in ALL}
SEEDS = range(24)
SCHEDULES = [Schedule.DAILY, Schedule.DAILY, Schedule.WEEKLY, Schedule.MONTHLY]


def traders(seed: int) -> list[EngineTrader]:
    r = random.Random(seed)
    n = r.randint(2, 5)
    out = []
    for i in range(n):
        symbols = tuple(r.sample(SYMBOLS, r.randint(1, 4)))
        share = D(r.choice([0, 1, 10, 100 // n, 100 // n])) / 100

        def weights(
            day: date, key: int = seed * 100 + i, symbols: tuple[str, ...] = symbols
        ) -> dict[str, D]:
            rr = random.Random(key * 1_000_003 + day.toordinal() // 4)  # kept for some days
            return {s: D(rr.choice([0, 0, 30, 60, 100])) / 100 / len(symbols) for s in symbols}

        out.append(EngineTrader(f"t{i}", Func(weights), symbols, r.choice(SCHEDULES), share))
    return out


@cache
def simulate(seed: int) -> MultiResult:
    data: dict[str, Any] = market(1000 + seed, 120, drift=-8 if seed % 2 else 0)
    risk = [
        limits(trader_max_drawdown="0.3", max_order_share="0.5"),
        limits(trader_max_drawdown="0.2", system_max_drawdown="0.15",
               max_symbol_capital_share="0.4", max_cost_share="0.005", max_order_share="0.2"),
        limits(system_max_drawdown="0.05", max_order_share="0.5"),
    ][seed % 3]  # fmt: skip
    cash = D([20_000, 100_000, 1_000_000][seed % 7 % 3]) + D("0.37")
    return run_multi_backtest(
        traders=traders(seed), risk_config=risk, run_id=f"run{seed}", initial_cash_sek=cash, **data
    )


def signed(p: TraderPart) -> D:
    return p.quantity if p.side is Side.BUY else -p.quantity


def check_invariants(r: MultiResult) -> None:
    start = {t: p[0].cash["SEK"] for t, p in r.trader_equity.items()}
    cash: dict[str, dict[str, D]] = {t: defaultdict(D, SEK=v) for t, v in start.items()}
    held: dict[str, dict[str, D]] = {t: defaultdict(D) for t in start}
    for i, point in enumerate(r.equity_curve):
        day = point.session
        for e in (e for e in r.cash_events if e.event.session == day):
            cash[e.trader_id][e.event.currency] += e.event.amount
            held[e.trader_id][e.event.symbol] += e.event.quantity_after - e.event.quantity_before
        for f in (f for f in r.trader_fills if f.session == day):
            p = f.part
            flow = p.sek if p.side is Side.SELL else -p.sek
            cash[p.trader_id]["SEK"] += flow - (p.fx_fee_sek or 0)
            held[p.trader_id][f.symbol] += signed(p)
        # The results alone rebuild every book, and the books sum to the broker's state.
        for tid, points in r.trader_equity.items():
            mine = points[i]
            assert mine.session == day
            assert {c: v for c, v in mine.cash.items() if v} == {
                c: v for c, v in cash[tid].items() if v
            }
            assert dict(mine.positions) == {s: q for s, q in held[tid].items() if q}
            assert all(v >= 0 for v in mine.cash.values())
            assert all(q > 0 and q == int(q) for q in mine.positions.values())
        for s in SYMBOLS:
            assert point.positions.get(s, D(0)) == sum(h[s] for h in held.values())
        for ccy in ("SEK", "EUR"):
            total = sum((c[ccy] for c in cash.values()), r.unallocated_sek if ccy == "SEK" else 0)
            assert point.cash.get(ccy, D(0)) == total
        values = [p[i].total_value_sek for p in r.trader_equity.values()]
        diff = point.total_value_sek - sum(values) - r.unallocated_sek
        assert abs(diff) <= D("0.005") * (len(values) + 1)

    for fill in r.fills:
        mine_ = [f for f in r.trader_fills if (f.session, f.symbol) == (fill.session, fill.symbol)]
        market_ = [f.part for f in mine_ if f.kind == "market"]
        assert sum(p.quantity for p in market_) == fill.quantity
        assert sum(p.notional for p in market_) == fill.costs.notional
        assert sum(p.commission for p in market_) == fill.costs.commission
        assert sum(p.sek for p in market_) == fill.costs.sek_equiv
        assert sum(p.fx_fee_sek or 0 for p in market_) == fill.costs.fx_fee
    ids = [f.broker_id(r.run_id) + f.part.side.value for f in r.trader_fills]
    assert len(set(ids)) == len(ids)
    assert len({(x.run_key, x.stage) for x in r.risk_runs}) == len(r.risk_runs)
    assert all(0 <= b.funded <= b.requested for b in r.funding.values())
    for tid, day in r.trips.traders.items():  # sells only after a trip
        late = [f.part.side for f in r.trader_fills if f.part.trader_id == tid and f.session > day]
        assert Side.BUY not in late
    if r.trips.system:
        assert all(f.side is Side.SELL for f in r.fills if f.session > r.trips.system)
        assert all(d.decision.as_of < r.trips.system for d in r.decisions)


def seen_in(r: MultiResult) -> Counter[str]:
    seen = Counter("internal " + f.currency for f in r.trader_fills if f.kind == "internal")
    seen["system trip"] += r.trips.system is not None
    seen["trader trip"] += len(r.trips.traders)
    seen.update(n.note.reason.value for n in r.order_notes)
    for d in (d for x in r.risk_runs for d in x.decisions):
        seen["capital cap"] += d.rule is RiskRule.SYMBOL_CAP and "held_sek" in d.details
        seen["alert"] += d.action is RiskAction.ALERT
    return seen


@pytest.mark.parametrize("seed", SEEDS)
def test_invariants(seed: int) -> None:
    check_invariants(simulate(seed))  # the engine itself raises on a reconciliation difference


def test_every_scenario_is_exercised() -> None:
    seen = sum((seen_in(simulate(seed)) for seed in SEEDS), Counter[str]())
    for what in ("internal SEK", "internal EUR", "trader trip", "system trip", "capital cap",
                 "reduced_for_cash", "reduced_counterparty", "deferred_no_bar",
                 "cancelled_replaced", "halt_cancelled", "dropped_by_risk",
                 "dropped_after_split", "alert"):  # fmt: skip
        assert seen[what], (what, dict(seen))


@pytest.mark.parametrize("seed", [1, 2])
def test_two_runs_are_identical(seed: int) -> None:
    assert simulate.__wrapped__(seed) == simulate.__wrapped__(seed)
