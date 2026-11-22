"""Run strategies and the buy-and-hold benchmark over the same sessions, cash and costs. Pure."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from tradingbot.backtest.costs import CostConfig
from tradingbot.backtest.engine import BacktestResult, Schedule, run_backtest
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.backtest.metrics import Metrics, compute_metrics
from tradingbot.strategies.registry import build_strategy

DEFAULT_SCHEDULES: Mapping[str, Schedule] = {
    "buy_and_hold": Schedule.ONCE,
    "trend": Schedule.MONTHLY,
    "momentum": Schedule.MONTHLY,
}


@dataclass(frozen=True)
class StrategySpec:
    name: str
    params: Mapping[str, Any] = field(default_factory=dict)
    schedule: Schedule | None = None  # None: the strategy's default
    symbols: Sequence[str] | None = None  # None: all non-benchmark instruments


@dataclass(frozen=True)
class SeriesRun:
    label: str
    params: Mapping[str, Any]
    schedule: Schedule
    symbols: tuple[str, ...]
    result: BacktestResult
    metrics: Metrics


@dataclass(frozen=True)
class BacktestRun:
    start: date
    end: date
    cash: Decimal
    data_snapshot: str
    strategies: tuple[SeriesRun, ...]
    benchmark: SeriesRun


def run_all(
    inputs: BacktestInputs,
    specs: Sequence[StrategySpec],
    *,
    benchmark_symbol: str,
    start: date,
    end: date,
    cash: Decimal,
    cost_config: CostConfig,
) -> BacktestRun:
    """Raise ValueError for unknown symbols or strategies, bad params or an empty period."""
    _check_window(inputs, benchmark_symbol, start, end)
    runs = [
        run_series(
            inputs,
            spec,
            benchmark_symbol=benchmark_symbol,
            start=start,
            end=end,
            cash=cash,
            cost_config=cost_config,
        )
        for spec in specs
    ]
    bench = run_benchmark(
        inputs, benchmark_symbol, start=start, end=end, cash=cash, cost_config=cost_config
    )
    return BacktestRun(start, end, cash, inputs.data_snapshot, tuple(runs), bench)


def _check_window(inputs: BacktestInputs, benchmark_symbol: str, start: date, end: date) -> None:
    if benchmark_symbol not in {i.symbol for i in inputs.instruments}:
        raise ValueError(f"benchmark {benchmark_symbol!r} is not in the universe")
    if not any(start <= d <= end for d in inputs.sessions):
        raise ValueError(f"no trading sessions between {start} and {end}")


def run_series(
    inputs: BacktestInputs,
    spec: StrategySpec,
    *,
    benchmark_symbol: str,
    start: date,
    end: date,
    cash: Decimal,
    cost_config: CostConfig,
) -> SeriesRun:
    """One strategy over one window with fresh cash. Raise ValueError as `run_all` does."""
    _check_window(inputs, benchmark_symbol, start, end)
    default_symbols = sorted({i.symbol for i in inputs.instruments} - {benchmark_symbol})
    sched = spec.schedule or DEFAULT_SCHEDULES.get(spec.name, Schedule.MONTHLY)
    syms = sorted(spec.symbols) if spec.symbols is not None else default_symbols
    window = _Window(start, end, cash, cost_config)
    return _run_one(inputs, window, spec.name, spec.name, spec.params, sched, syms)


def run_benchmark(
    inputs: BacktestInputs,
    benchmark_symbol: str,
    *,
    start: date,
    end: date,
    cash: Decimal,
    cost_config: CostConfig,
) -> SeriesRun:
    """Buy and hold of the benchmark instrument over the same kind of window."""
    _check_window(inputs, benchmark_symbol, start, end)
    window = _Window(start, end, cash, cost_config)
    label = f"benchmark ({benchmark_symbol})"
    return _run_one(inputs, window, label, "buy_and_hold", {}, Schedule.ONCE, [benchmark_symbol])


@dataclass(frozen=True)
class _Window:
    start: date
    end: date
    cash: Decimal
    cost_config: CostConfig


def _run_one(
    inputs: BacktestInputs,
    w: _Window,
    label: str,
    name: str,
    params: Mapping[str, Any],
    schedule: Schedule,
    symbols: list[str],
) -> SeriesRun:
    unknown = sorted(set(symbols) - {i.symbol for i in inputs.instruments})
    if unknown:
        raise ValueError(f"unknown symbols: {', '.join(unknown)}")
    result = run_backtest(
        strategy=build_strategy(name, params, symbols),
        instruments=[i for i in inputs.instruments if i.symbol in symbols],
        bars={s: inputs.bars[s] for s in symbols},
        fx_rates=inputs.fx_rates,
        sessions=inputs.sessions,
        start=w.start,
        end=w.end,
        schedule=schedule,
        initial_cash_sek=w.cash,
        cost_config=w.cost_config,
        corporate_actions={s: inputs.corporate_actions[s] for s in symbols},
        data_snapshot=inputs.data_snapshot,
    )
    return SeriesRun(
        label, params, schedule, tuple(symbols), result, compute_metrics(result, w.cash)
    )
