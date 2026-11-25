"""Metrics and report values of multi-trader runs (parity: test_multi_engine_parity.py)."""

from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import cost_config, flat_bars
from ledger_helpers import D0, D1, D2, D3, DAYS, golden
from multi_helpers import run, trader
from test_multi_engine_random import SEEDS, simulate

from tradingbot.backtest.engine import NoteReason, OrderNote, Schedule
from tradingbot.backtest.metrics import Metrics
from tradingbot.backtest.multi_report import report_run, trader_fills
from tradingbot.backtest.multi_types import FundedBuys, MultiResult, RiskRun, TraderNote, Trips
from tradingbot.domain.side import Side
from tradingbot.risk import RiskAction, RiskDecision, RiskRule


def metrics(result: MultiResult, tid: str) -> Metrics:
    m = report_run(result).traders[tid].metrics
    assert m is not None
    return m


def test_internal_parts_are_trades_without_costs() -> None:
    result = golden()
    a, b, system = metrics(result, "a"), metrics(result, "b"), report_run(result).system
    # a: buys 40 000 and sells 5720 on the market, crosses 140 * 110 = 15 400
    assert (a.n_trades, a.n_buys, a.n_sells) == (3, 1, 2)
    assert (a.total_traded_sek, a.commission_sek, a.fx_fee_sek) == (D(61120), D(30), D(0))
    # b: buys 1500 EUR at 10 and sells 50 EUR at 10.50; 3 EUR and 0.50 EUR commission
    assert (b.n_trades, b.n_buys, b.n_sells) == (3, 2, 1)
    assert (b.total_traded_sek, b.commission_sek, b.fx_fee_sek) == (D(30925), D("35.25"), D(40))
    # the system has the real market orders only
    assert (system.n_trades, system.total_traded_sek) == (4, D(61245))
    assert (system.commission_sek, system.fx_fee_sek) == (D("65.25"), D(40))
    assert (a.start_value, b.start_value) == (D(50000), D(30000))
    # a: 31 090 + 13 * 1792; b: 1393.75 + (13.52 + 29 * 50) * 10.50 + 8 * 1792
    assert (a.end_value, b.end_value) == (D("54386"), D("31096.71"))
    assert (system.start_value, system.end_value) == (D("100000.01"), D("105482.72"))


def test_slippage_is_split_by_market_shares() -> None:
    result = run(
        [trader(t, {D0: {"AAA": w}}, "0.5", ["AAA"], Schedule.ONCE)
         for t, w in (("a", "0.5"), ("b", "0.25"))],
        DAYS,
        {"AAA": flat_bars(DAYS, "100")},
        capital="1200",
        costs=cost_config("3"),
    )  # fmt: skip
    # 3 + 1 shares at 100.03: 400.12 - 400 = 0.12
    assert [metrics(result, t).slippage_sek for t in "ab"] == [D("0.09"), D("0.03")]
    (a,), (b,) = trader_fills(result).values()
    assert (a.costs.ref_notional, a.costs.ref_price) == (D("300.00"), D(100))
    assert (b.costs.ref_notional, b.costs.slippage_cost) == (D("100.00"), D("0.03"))


@pytest.mark.parametrize("seed", SEEDS)
def test_random_parts_sum_to_the_market_orders(seed: int) -> None:
    result = simulate(seed)
    sums: dict[tuple[date, str], dict[str, D]] = defaultdict(lambda: defaultdict(D))
    n = 0
    for fills in trader_fills(result).values():
        n += len(fills)
        for f in fills:
            c = f.costs
            if c.commission or c.slippage_cost or c.fx_fee:
                for k in ("commission", "slippage_cost", "fx_fee"):
                    sums[f.session, f.symbol][k] += getattr(c, k)
            assert c.slippage_cost == abs(c.notional - c.ref_notional)
    assert n == len(result.trader_fills)
    assert sums == {
        (f.session, f.symbol): {
            k: getattr(f.costs, k) for k in ("commission", "slippage_cost", "fx_fee")
        }
        for f in result.fills
    }
    report = report_run(result)
    found = [x.metrics for x in report.traders.values() if x.metrics is not None]
    market = [f for f in result.trader_fills if f.kind == "market"]
    internal = [f for f in result.trader_fills if f.kind == "internal"]
    assert sum(m.n_trades for m in found) == len(market) + len(internal)
    buys = [f for f in (*market, *internal) if f.part.side is Side.BUY]
    assert sum(m.n_buys for m in found) == len(buys)
    assert report.system.n_trades == len(result.fills)
    for tid, points in result.trader_equity.items():
        m = report.traders[tid].metrics
        assert (m is None) == (not points[0].cash["SEK"])
        assert m is None or m.end_value == points[-1].total_value_sek


def test_traders_without_capital_or_trades() -> None:
    plans: dict[str, tuple[dict[date, dict[str, str]], str]] = {
        "idle": ({D0: {}}, "0.5"),
        "none": ({D0: {"AAA": "1"}}, "0"),
    }
    result = run(
        [trader(t, plan, share, ["AAA"]) for t, (plan, share) in plans.items()],
        DAYS,
        {"AAA": flat_bars(DAYS, "100")},
    )
    report = report_run(result)
    none, idle = report.traders["none"], report.traders["idle"].metrics
    assert (none.metrics, none.funding, none.shortfall_share) == (None, FundedBuys(), None)
    assert idle is not None
    assert (idle.n_trades, idle.turnover, idle.total_return, idle.cagr) == (0, 0, 0, 0)
    assert (idle.max_drawdown, idle.sharpe, idle.sortino, idle.calmar) == (0, None, None, None)
    assert (idle.profit_factor, idle.cost_share, idle.total_costs_sek) == (None, None, 0)
    assert report.system.n_trades == 0


def test_report_values() -> None:
    def note(tid: str, reason: NoteReason, side: Side = Side.BUY) -> TraderNote:
        return TraderNote(tid, OrderNote(D1, "AAA", side, D(1), reason))

    def decision(rule: RiskRule) -> RiskDecision:
        return RiskDecision(rule, RiskAction.ALERT, None, None, "x")

    cap, halt = decision(RiskRule.SYMBOL_CAP), decision(RiskRule.SYSTEM_DRAWDOWN)
    trim = replace(cap, action=RiskAction.TRIMMED)
    result = replace(
        golden(),
        order_notes=(
            note("a", NoteReason.REDUCED_FOR_CASH),
            note("a", NoteReason.REDUCED_FOR_CASH),
            note("a", NoteReason.SKIPPED_NO_CASH),
            note("a", NoteReason.DROPPED_AFTER_SPLIT),  # a buy
            note("b", NoteReason.DROPPED_AFTER_SPLIT, Side.SELL),
            note("b", NoteReason.REDUCED_COUNTERPARTY, Side.SELL),
        ),
        funding={"a": FundedBuys(D(1000), D(985)), "b": FundedBuys()},
        risk_runs=(
            RiskRun("r:1", "targets", D1, (cap, trim)),
            RiskRun("r:2", "orders", D2, (cap, halt)),
        ),
        trips=Trips(D3, {"b": D2}),
    )
    report = report_run(result)
    a, b = report.traders["a"], report.traders["b"]
    assert (a.funding, a.shortfall_share) == (FundedBuys(D(1000), D(985)), D("0.015"))
    assert (a.reduced_buys, a.skipped_buys, a.dropped_after_split_sells) == (2, 1, 0)
    assert (b.reduced_buys, b.skipped_buys, b.dropped_after_split_sells) == (0, 0, 1)
    assert (a.disabled_on, b.disabled_on, b.shortfall_share) == (None, D2, None)
    assert report.system_tripped_on == D3
    assert report.risk_decisions == {
        (RiskRule.SYMBOL_CAP, RiskAction.ALERT): 2,
        (RiskRule.SYMBOL_CAP, RiskAction.TRIMMED): 1,
        (RiskRule.SYSTEM_DRAWDOWN, RiskAction.ALERT): 1,
    }


def test_a_run_that_starts_with_positions_raises() -> None:
    result = golden()
    point = replace(result.equity_curve[0], positions={"AAA": D(1)})
    with pytest.raises(ValueError, match="r: the first equity point is not pre-trade"):
        report_run(replace(result, equity_curve=(point, *result.equity_curve[1:])))
