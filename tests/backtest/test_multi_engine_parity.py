"""One trader, share 1 and permissive limits: the multi engine equals `run_backtest`."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from decimal import Decimal as D
from functools import cache

import pytest
from multi_helpers import ALL, limits, market

from tradingbot.backtest.engine import BacktestResult, NoteReason, OrderNote, Schedule, run_backtest
from tradingbot.backtest.metrics import compute_metrics
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_report import report_run
from tradingbot.backtest.multi_types import EngineTrader, MultiResult
from tradingbot.domain.side import Side
from tradingbot.strategies.registry import build_strategy

SEEDS = range(6)
SYMBOLS = tuple(i.symbol for i in ALL)
CASES: list[tuple[str, dict[str, object], Schedule]] = [
    ("buy_and_hold", {}, Schedule.ONCE),
    ("buy_and_hold", {}, Schedule.WEEKLY),
    ("trend", {"window": 10}, Schedule.DAILY),
    ("trend", {"window": 20}, Schedule.MONTHLY),
    ("momentum", {"lookback": 10, "top_n": 1}, Schedule.DAILY),
    ("momentum", {"lookback": 20, "top_n": 2}, Schedule.WEEKLY),
]


@cache
def both(seed: int, case: int) -> tuple[BacktestResult, MultiResult]:
    name, params, schedule = CASES[case]
    data = market(seed)
    strategy = build_strategy(name, params, SYMBOLS)
    cash = D("100000.00")
    one = run_backtest(strategy=strategy, schedule=schedule, initial_cash_sek=cash, **data)
    multi = run_multi_backtest(
        traders=[EngineTrader("t", strategy, SYMBOLS, schedule, D(1))],
        risk_config=limits(),
        run_id="r",
        initial_cash_sek=cash,
        **data,
    )
    return one, multi


@pytest.mark.parametrize("case", range(len(CASES)), ids=[f"{n}-{s.value}" for n, _, s in CASES])
@pytest.mark.parametrize("seed", SEEDS)
def test_parity(seed: int, case: int) -> None:
    one, multi = both(seed, case)
    assert one.fills and multi.fills == one.fills
    assert multi.equity_curve == one.equity_curve
    assert multi.start_unallocated_sek == 0
    for mine, system in zip(multi.trader_equity["t"], one.equity_curve, strict=True):
        assert mine.total_value_sek == system.total_value_sek
        assert mine.positions == system.positions
        assert {c: v for c, v in mine.cash.items() if v} == {
            c: v for c, v in system.cash.items() if v
        }

    def by_session(notes: Iterable[OrderNote]) -> list[OrderNote]:
        # A sale that pays nothing is stopped by rule 7 or by funding, not by SimBroker.
        stopped = (NoteReason.DROPPED_BY_RISK, NoteReason.NO_PROCEEDS_ALERT)
        out = [
            replace(n, reason=NoteReason.SKIPPED_NO_PROCEEDS)
            if n.reason in stopped and n.side is Side.SELL
            else n
            for n in notes
        ]
        return sorted(out, key=lambda n: (n.session, n.symbol, n.side, n.reason))

    assert by_session(n.note for n in multi.order_notes) == by_session(one.order_notes)
    # zero credits (a dividend that rounds to 0.00) are not trader events
    assert tuple(e.event for e in multi.cash_events) == tuple(
        e for e in one.cash_events if e.amount or e.kind == "split"
    )
    assert tuple(d.decision for d in multi.decisions) == one.decisions
    for rf in (D(0), D("0.03")):
        report = report_run(multi, risk_free_annual=rf)
        expected = compute_metrics(one, D("100000.00"), risk_free_annual=rf)
        assert report.system == report.traders["t"].metrics == expected
    assert multi.trips.system is None and not multi.trips.traders


def test_every_scenario_is_exercised() -> None:
    seen: Counter[str] = Counter()
    for seed in SEEDS:
        for case in range(len(CASES)):
            one, _ = both(seed, case)
            seen.update(n.reason for n in one.order_notes)
            seen.update(e.kind for e in one.cash_events)
            seen.update(f"{f.side.value} {f.costs.currency}" for f in one.fills)
    for what in (NoteReason.DEFERRED_NO_BAR, NoteReason.REDUCED_FOR_CASH,
                 NoteReason.CANCELLED_REPLACED, NoteReason.DROPPED_AFTER_SPLIT,
                 "dividend", "split", "BUY SEK", "SELL SEK", "BUY EUR", "SELL EUR"):  # fmt: skip
        assert seen[what], (what, dict(seen))
