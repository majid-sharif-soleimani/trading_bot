from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from engine_helpers import cost_config
from run_helpers import BENCH, START, synthetic_inputs

from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.report import render_report
from tradingbot.backtest.run import BacktestRun, StrategySpec, run_all
from tradingbot.strategies.registry import STRATEGY_NAMES

END = date(2012, 3, 30)


def run(specs: list[StrategySpec]) -> BacktestRun:
    return run_all(
        synthetic_inputs(),
        specs,
        benchmark_symbol=BENCH.symbol,
        start=START,
        end=END,
        cash=Decimal(100000),
        cost_config=cost_config("5"),
    )


def all_specs() -> list[StrategySpec]:
    return [StrategySpec(n, {"window": 20} if n == "trend" else {}) for n in STRATEGY_NAMES]


def test_all_strategies_and_benchmark_share_window_and_cash() -> None:
    r = run(all_specs())
    assert [s.label for s in r.strategies] == list(STRATEGY_NAMES)
    series = [*r.strategies, r.benchmark]
    first = {s.result.equity_curve[0].session for s in series}
    assert first == {START}
    assert all(s.metrics.start_value == Decimal(100000) for s in series)
    assert r.benchmark.symbols == ("BCH",)
    assert r.benchmark.schedule is Schedule.ONCE
    assert r.benchmark.metrics.n_trades == 1
    assert r.strategies[0].symbols == ("AAA", "BBB")  # benchmark excluded by default
    assert r.strategies[1].schedule is Schedule.MONTHLY


def test_overrides() -> None:
    r = run([StrategySpec("trend", {"window": 20}, Schedule.WEEKLY, ["AAA"])])
    assert r.strategies[0].symbols == ("AAA",)
    assert r.strategies[0].schedule is Schedule.WEEKLY


def test_bad_input_raises() -> None:
    with pytest.raises(ValueError, match="unknown strategy"):
        run([StrategySpec("nope")])
    with pytest.raises(ValueError, match="unknown symbols"):
        run([StrategySpec("buy_and_hold", symbols=["ZZZ"])])
    with pytest.raises(ValueError, match="Extra inputs"):
        run([StrategySpec("trend", {"bogus": 1})])


def test_report_contents_and_determinism() -> None:
    r = run(all_specs())
    html = render_report(r, cost_file="costs.yaml")
    for label in (*STRATEGY_NAMES, "benchmark (BCH)", "costs.yaml", r.data_snapshot):
        assert label in html
    assert html.count("<svg") == 2
    assert "Max drawdown" in html
    assert "Survivorship bias" in html
    assert render_report(run(all_specs()), cost_file="costs.yaml") == html


def test_report_escapes_and_shows_na() -> None:
    r = run([StrategySpec("buy_and_hold", {"weights": {"AAA": Decimal("0.5")}})])
    evil = "<script>alert(1)</script>"
    html = render_report(r, cost_file=evil)
    assert evil not in html
    assert "&lt;script&gt;" in html
    assert "n/a" in render_report(_run_with_none_metrics(), cost_file="c.yaml")


def _run_with_none_metrics() -> BacktestRun:
    r = run([StrategySpec("buy_and_hold")])
    m = replace(r.strategies[0].metrics, sharpe=None, cagr=None, drawdown_peak_date=None)
    return replace(r, strategies=(replace(r.strategies[0], metrics=m),))
