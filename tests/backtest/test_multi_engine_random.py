"""Seeded random multi-trader runs: invariants, determinism, and replay of the results."""

import random
from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import date
from decimal import Decimal as D
from fractions import Fraction as F
from functools import cache
from itertools import pairwise
from typing import Any
from unittest.mock import patch

import pytest
from multi_helpers import ALL, Func, limits, market

from tradingbot.backtest import multi_engine
from tradingbot.backtest.corporate_actions import Split
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_types import EngineTrader, MultiResult
from tradingbot.coordinator import TraderPart
from tradingbot.domain.side import Side
from tradingbot.risk import RiskAction, RiskRule, SystemStatus
from tradingbot.strategies.base import TargetPortfolio

SYMBOLS = [i.symbol for i in ALL]
CURRENCY = {i.symbol: i.currency for i in ALL}
CLIPPED = range(24, 36)  # small order cap and rising prices, so exits are clipped
SEEDS = range(CLIPPED.stop)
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


class AuditedRun(multi_engine._Run):
    """Checks the order cap and that no decided sell is sold twice, exactly, every session."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.cap: dict[str, F] = {}  # shares that fit below the order cap, after splits
        # (trader, symbol) -> shares of the decided sell not sold yet, after splits
        self.unsold: dict[tuple[str, str], F] = {}

    def split(self, day: date, spl: Split) -> None:
        super().split(day, spl)
        ratio = F(spl.ratio)
        if spl.symbol in self.cap:
            self.cap[spl.symbol] *= ratio
        for key in self.unsold:
            if key[1] == spl.symbol:
                self.unsold[key] *= ratio

    def fill(self, day: date) -> None:
        n, m = len(self.fills), len(self.trader_fills)
        super().fill(day)
        for fill in self.fills[n:]:
            assert F(fill.quantity) <= self.cap[fill.symbol]
        for f in self.trader_fills[m:]:
            if f.part.side is Side.SELL:
                key = f.part.trader_id, f.symbol
                self.unsold[key] -= F(f.part.quantity)
                assert self.unsold[key] >= 0
        self.check_unsold()

    def check_unsold(self) -> None:
        for p in self.pending:  # sold so far + today's part + the rest <= decided
            if p.order.delta < 0:
                assert F(-p.order.delta) <= self.unsold[p.order.trader_id, p.order.symbol]

    def plan(
        self,
        day: date,
        status: SystemStatus,
        targets: Mapping[str, TargetPortfolio],
        carried: Any,
        navs: Mapping[str, D],
        capital: D,
    ) -> None:
        super().plan(day, status, targets, carried, navs, capital)
        kept = {(p.order.trader_id, p.order.symbol) for p in carried}
        for p in self.pending:
            o = p.order
            if o.delta < 0 and (o.trader_id, o.symbol) not in kept:  # decided today
                assert -o.delta <= self.books.by_trader[o.trader_id].positions[o.symbol]
                self.unsold[o.trader_id, o.symbol] = F(-o.delta)
        self.check_unsold()
        limit = F(self.risk_config.max_order_share) * F(capital) + F(1, 10**9)
        self.cap = {}
        for symbol, net in self.approved.items():
            share = F(self.last_close[symbol]) * F(self.quote(symbol, day))
            assert F(net.quantity) * share <= limit
            self.cap[symbol] = limit / share


@cache
def data(seed: int) -> dict[str, Any]:
    return market(1000 + seed, 120, drift=8 if seed in CLIPPED else -8 if seed % 2 else 0)


@cache
def simulate(seed: int) -> MultiResult:
    risk = [
        limits(trader_max_drawdown="0.3", max_order_share="0.5"),
        limits(trader_max_drawdown="0.2", system_max_drawdown="0.15",
               max_symbol_capital_share="0.4", max_cost_share="0.005", max_order_share="0.2"),
        limits(system_max_drawdown="0.05", max_order_share="0.5"),
    ][seed % 3]  # fmt: skip
    if seed in CLIPPED:
        risk = limits(max_order_share="0.05", **{
            "system_max_drawdown" if seed % 2 else "trader_max_drawdown": "0.1"
        })  # fmt: skip
    cash = D([20_000, 100_000, 1_000_000][seed % 7 % 3]) + D("0.37")
    with patch.object(multi_engine, "_Run", AuditedRun):
        return run_multi_backtest(
            traders=traders(seed),
            risk_config=risk,
            run_id=f"run{seed}",
            initial_cash_sek=cash,
            **data(seed),
        )


def signed(p: TraderPart) -> D:
    return p.quantity if p.side is Side.BUY else -p.quantity


def check_invariants(r: MultiResult) -> None:
    start = {t: p[0].cash["SEK"] for t, p in r.trader_equity.items()}
    cash: dict[str, dict[str, D]] = {t: defaultdict(D, SEK=v) for t, v in start.items()}
    held: dict[str, dict[str, D]] = {t: defaultdict(D) for t in start}
    unallocated = r.start_unallocated_sek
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
        for tid in cash:
            cash[tid]["SEK"] += r.flows(tid).get(day, 0)
        unallocated += r.flows("unallocated").get(day, 0)
        assert unallocated >= 0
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
            total = sum((c[ccy] for c in cash.values()), unallocated if ccy == "SEK" else 0)
            assert point.cash.get(ccy, D(0)) == total
        values = [p[i].total_value_sek for p in r.trader_equity.values()]
        diff = point.total_value_sek - sum(values) - unallocated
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
    for symbol, clipped, day in clips(r):  # the cap holds at the next open, before a split
        split = any(
            (e.event.symbol, e.event.kind, e.event.session) == (symbol, "split", day)
            for e in r.cash_events
        )
        sold = [f.quantity for f in r.fills if (f.session, f.symbol) == (day, symbol)]
        assert len(sold) <= 1 and (split or all(q <= clipped for q in sold))
    if r.trips.system:
        assert all(f.side is Side.SELL for f in r.fills if f.session > r.trips.system)
        assert all(d.decision.as_of < r.trips.system for d in r.decisions)


def clips(r: MultiResult) -> list[tuple[str, D, date]]:
    """Clipped sells: symbol, shares allowed, the session they may trade in."""
    days = [p.session for p in r.equity_curve]
    return [
        (d.symbol or "", D(d.details["clipped_quantity"]), days[days.index(x.decision_date) + 1])
        for x in r.risk_runs
        for d in x.decisions
        if d.rule is RiskRule.ORDER_SIZE and d.action is RiskAction.TRIMMED
    ]


def seen_in(r: MultiResult) -> Counter[str]:
    seen = Counter("internal " + f.currency for f in r.trader_fills if f.kind == "internal")
    seen["system trip"] += r.trips.system is not None
    seen["trader trip"] += len(r.trips.traders)
    seen.update(n.note.reason.value for n in r.order_notes)
    for d in (d for x in r.risk_runs for d in x.decisions):
        seen["capital cap"] += d.rule is RiskRule.SYMBOL_CAP and "held_sek" in d.details
        seen["alert"] += d.action is RiskAction.ALERT
    by_fill = {(f.session, f.symbol): f for f in r.fills}
    later = {p.session: q.session for p, q in pairwise(r.equity_curve)}
    for symbol, clipped, day in clips(r):
        fill = by_fill.get((day, symbol))
        if fill is None or fill.quantity != clipped:
            continue
        seen["clipped"] += 1
        day_fills = [f for f in r.trader_fills if (f.session, f.symbol) == (day, symbol)]
        seen["clipped crossing"] += any(f.kind == "internal" for f in day_fills)
        seen["clipped, several sellers"] += (
            len({f.part.trader_id for f in day_fills if f.part.side is Side.SELL}) > 1
        )
        seen["clipped again"] += any(
            x.decision_date == day
            and any(d.rule is RiskRule.ORDER_SIZE and d.symbol == symbol for d in x.decisions)
            for x in r.risk_runs
        )
        # The seller does not decide on `day`, yet its rest is sold at the next open.
        deciders = {d.trader_id for d in r.decisions if d.decision.as_of == day}
        seen["held-back rest sold"] += any(
            f.session == later.get(day)
            and f.symbol == symbol
            and f.part.side is Side.SELL
            and f.part.trader_id not in deciders | set(r.trips.traders)
            and r.trips.system is None
            for f in r.trader_fills
        )
    return seen


@pytest.mark.parametrize("seed", SEEDS)
def test_invariants(seed: int) -> None:
    check_invariants(simulate(seed))  # the engine itself raises on a reconciliation difference


def test_every_scenario_is_exercised() -> None:
    seen = sum((seen_in(simulate(seed)) for seed in SEEDS), Counter[str]())
    for what in ("internal SEK", "internal EUR", "trader trip", "system trip", "capital cap",
                 "reduced_for_cash", "reduced_counterparty", "deferred_no_bar",
                 "cancelled_replaced", "halt_cancelled", "dropped_by_risk",
                 "dropped_after_split", "alert", "clipped", "clipped crossing",
                 "clipped, several sellers", "clipped again", "held-back rest sold"):  # fmt: skip
        assert seen[what], (what, dict(seen))


@pytest.mark.parametrize("seed", [1, 2])
def test_two_runs_are_identical(seed: int) -> None:
    assert simulate.__wrapped__(seed) == simulate.__wrapped__(seed)
