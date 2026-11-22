"""Robustness tools: out-of-sample split, parameter sweep, walk-forward, crisis periods. Pure.

Every sub-run starts with fresh initial cash on its window start. Strategies warm up on the
stored history before the window (the inputs hold it). The benchmark always runs over exactly
the same window, cash and costs. No database, clock or network.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from itertools import product
from typing import Any

from tradingbot.backtest.costs import CostConfig
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.backtest.metrics import Metrics, value_series_metrics
from tradingbot.backtest.run import (
    BacktestRun,
    SeriesRun,
    StrategySpec,
    run_all,
    run_benchmark,
    run_series,
)

log = logging.getLogger(__name__)

Params = Mapping[str, Any]
Grids = Mapping[str, tuple[Params, ...]]

SPLIT_FRACTION = Decimal("0.7")
MIN_TAIL_SESSIONS = 20
TREND_WINDOWS = (150, 180, 200, 220, 250)
MOMENTUM_LOOKBACKS = (63, 126, 189, 252)
MOMENTUM_TOP_N = (1, 2)
DEFAULT_GRIDS: Grids = {
    "trend": tuple({"window": w} for w in TREND_WINDOWS),
    "momentum": tuple(
        {"lookback": lb, "top_n": n} for lb, n in product(MOMENTUM_LOOKBACKS, MOMENTUM_TOP_N)
    ),
}
CRISIS_PERIODS: tuple[tuple[str, date, date], ...] = (
    ("2008 financial crisis", date(2008, 1, 1), date(2009, 3, 31)),
    ("2020 COVID crash", date(2020, 2, 19), date(2020, 4, 30)),
    ("2022 inflation bear market", date(2022, 1, 1), date(2022, 12, 31)),
)


@dataclass(frozen=True)
class SplitRow:
    label: str
    in_sample: Metrics
    out_sample: Metrics


@dataclass(frozen=True)
class SplitResult:
    split: date
    in_sample: tuple[date, date]
    out_sample: tuple[date, date]
    rows: tuple[SplitRow, ...]  # strategies, then the benchmark


@dataclass(frozen=True)
class SweepPoint:
    params: Params
    in_sample: Metrics
    out_sample: Metrics


@dataclass(frozen=True)
class SweepResult:
    strategy: str
    points: tuple[SweepPoint, ...]  # empty: no grid
    note: str | None
    cagr_range: tuple[Decimal | None, Decimal | None]  # in-sample min, max
    sharpe_range: tuple[Decimal | None, Decimal | None]


@dataclass(frozen=True)
class Fold:
    train: tuple[date, date]
    test: tuple[date, date]


@dataclass(frozen=True)
class FoldResult:
    fold: Fold
    chosen: Params
    test: Metrics
    benchmark: Metrics


@dataclass(frozen=True)
class WalkForwardResult:
    strategy: str
    folds: tuple[FoldResult, ...]
    chained_return: Decimal | None  # product of (1 + test return) - 1, positions reset per fold
    chained_benchmark: Decimal | None


@dataclass(frozen=True)
class CrisisRow:
    name: str
    start: date
    end: date
    covered: bool
    covered_range: tuple[date, date] | None  # the overlap with the backtest, if partial
    stats: tuple[tuple[str, Decimal, Decimal], ...]  # label, total return, max drawdown


@dataclass(frozen=True)
class RobustnessResult:
    start: date
    end: date
    cash: Decimal
    data_snapshot: str
    train_years: int
    test_years: int
    grids: Grids
    split: SplitResult
    sweeps: tuple[SweepResult, ...]
    walk_forward: tuple[WalkForwardResult, ...]
    crisis: tuple[CrisisRow, ...]


@dataclass(frozen=True)
class Context:
    inputs: BacktestInputs
    benchmark: str
    cash: Decimal
    costs: CostConfig

    _bench_cache: dict[tuple[date, date], SeriesRun] = field(default_factory=dict)

    def run_strategy(
        self, name: str, params: Params, start: date, end: date, stage: str = "run"
    ) -> SeriesRun:
        try:
            return run_series(
                self.inputs,
                StrategySpec(name, params),
                benchmark_symbol=self.benchmark,
                start=start,
                end=end,
                cash=self.cash,
                cost_config=self.costs,
            )
        except ValueError as exc:
            raise ValueError(
                f"{stage}: strategy {name} params {dict(params)} window {start}..{end}: {exc}"
            ) from exc

    def run_benchmark(self, start: date, end: date) -> SeriesRun:
        """Computed once per window and shared by all strategies."""
        key = (start, end)
        if key not in self._bench_cache:
            try:
                self._bench_cache[key] = run_benchmark(
                    self.inputs,
                    self.benchmark,
                    start=start,
                    end=end,
                    cash=self.cash,
                    cost_config=self.costs,
                )
            except ValueError as exc:
                raise ValueError(f"benchmark window {start}..{end}: {exc}") from exc
        return self._bench_cache[key]


def default_split(sessions: Sequence[date], start: date, end: date) -> date:
    """The session at index int(0.7 * n) of the n sessions in [start, end]."""
    days = [d for d in sessions if start <= d <= end]
    if len(days) < 2:
        raise ValueError(f"need at least 2 sessions between {start} and {end}")
    return days[int(SPLIT_FRACTION * len(days))]


def _window_sessions(sessions: Sequence[date], first: date, last: date) -> list[date]:
    return [d for d in sessions if first <= d <= last]


def split_windows(
    sessions: Sequence[date], start: date, end: date, split: date
) -> tuple[tuple[date, date], tuple[date, date]]:
    """In-sample [first, last session before split] and out-of-sample [split, last]."""
    before = _window_sessions(sessions, start, split - timedelta(days=1))
    after = _window_sessions(sessions, split, end)
    if not before or not after:
        raise ValueError(f"split {split} leaves no sessions on one side within {start}..{end}")
    return (before[0], before[-1]), (after[0], after[-1])


def out_of_sample_split(
    ctx: Context, names: Sequence[str], start: date, end: date, split: date
) -> SplitResult:
    ins, oos = split_windows(ctx.inputs.sessions, start, end, split)
    log.info("robustness: out-of-sample split %s (IS %s, OOS %s)", split, ins, oos)
    rows = [
        SplitRow(
            n,
            ctx.run_strategy(n, {}, *ins, stage="split in-sample").metrics,
            ctx.run_strategy(n, {}, *oos, stage="split out-of-sample").metrics,
        )
        for n in names
    ]
    b_in, b_out = ctx.run_benchmark(*ins), ctx.run_benchmark(*oos)
    return SplitResult(split, ins, oos, (*rows, SplitRow(b_in.label, b_in.metrics, b_out.metrics)))


def parameter_sweep(
    ctx: Context,
    name: str,
    grid: tuple[Params, ...],
    ins: tuple[date, date],
    oos: tuple[date, date],
) -> SweepResult:
    log.info("robustness: parameter sweep %s, %d points", name, len(grid))
    if not grid:
        return SweepResult(name, (), "no parameter grid", (None, None), (None, None))
    points = tuple(
        SweepPoint(
            p,
            ctx.run_strategy(name, p, *ins, stage="sweep in-sample").metrics,
            ctx.run_strategy(name, p, *oos, stage="sweep out-of-sample").metrics,
        )
        for p in grid
    )
    cagrs = [c for c in (pt.in_sample.cagr for pt in points) if c is not None]
    sharpes = [s for s in (pt.in_sample.sharpe for pt in points) if s is not None]
    return SweepResult(
        name,
        points,
        None,
        (min(cagrs), max(cagrs)) if cagrs else (None, None),
        (min(sharpes), max(sharpes)) if sharpes else (None, None),
    )


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 February
        return d.replace(year=d.year + years, day=28)


def make_folds(
    sessions: Sequence[date], start: date, end: date, train_years: int, test_years: int
) -> list[Fold]:
    """Rolling calendar-year folds clipped to sessions; step = test length.

    A final partial test fold is kept only with at least MIN_TAIL_SESSIONS sessions.
    """
    if train_years < 1 or test_years < 1:
        raise ValueError("train and test years must be at least 1")
    folds: list[Fold] = []
    k = 0
    while True:
        t0 = _add_years(start, k * test_years)
        t1 = _add_years(start, k * test_years + train_years)
        t2 = _add_years(start, (k + 1) * test_years + train_years)
        train = _window_sessions(sessions, t0, min(t1 - timedelta(days=1), end))
        test = _window_sessions(sessions, t1, min(t2 - timedelta(days=1), end))
        if not train or not test:
            break
        complete = end >= t2 - timedelta(days=1)
        if not complete and len(test) < MIN_TAIL_SESSIONS:
            break
        folds.append(Fold((train[0], train[-1]), (test[0], test[-1])))
        if not complete:
            break
        k += 1
    return folds


def _best(candidates: Sequence[Metrics]) -> int:
    """Index of the highest Sharpe; None ranks lowest, ties go to the first."""
    best_index = 0
    best_sharpe: Decimal | None = None
    for i, m in enumerate(candidates):
        if m.sharpe is not None and (best_sharpe is None or m.sharpe > best_sharpe):
            best_index, best_sharpe = i, m.sharpe
    return best_index


def walk_forward(
    ctx: Context, name: str, grid: tuple[Params, ...], folds: Sequence[Fold]
) -> WalkForwardResult:
    log.info("robustness: walk-forward %s, %d folds", name, len(folds))
    if not grid:
        return WalkForwardResult(name, (), None, None)
    results = []
    for f in folds:
        log.info("robustness: %s fold train %s test %s", name, f.train, f.test)
        # Selection sees the train window only; the test window is run afterwards.
        chosen = grid[
            _best(
                [
                    ctx.run_strategy(name, p, *f.train, stage="walk-forward train").metrics
                    for p in grid
                ]
            )
        ]
        results.append(
            FoldResult(
                f,
                chosen,
                ctx.run_strategy(name, chosen, *f.test, stage="walk-forward test").metrics,
                ctx.run_benchmark(*f.test).metrics,
            )
        )
    return WalkForwardResult(
        name,
        tuple(results),
        _chain([r.test.total_return for r in results]),
        _chain([r.benchmark.total_return for r in results]),
    )


def _chain(returns: Sequence[Decimal]) -> Decimal | None:
    if not returns:
        return None
    total = Decimal(1)
    for r in returns:
        total *= 1 + r
    return total - 1


def _reaches(last_session: date, p1: date) -> bool:
    """True if the data reaches the period end: p1 is on or before the last session, or only
    weekend days lie between them (no session can be missing)."""
    gap = (last_session + timedelta(days=k) for k in range(1, (p1 - last_session).days + 1))
    return all(d.weekday() >= 5 for d in gap)


def crisis_breakdown(
    run: BacktestRun, periods: Sequence[tuple[str, date, date]] = CRISIS_PERIODS
) -> tuple[CrisisRow, ...]:
    """Slice the full-window equity curves; the base is the value on the session before."""
    series = [*run.strategies, run.benchmark]
    days = [p.session for p in run.benchmark.result.equity_curve]
    rows = []
    for name, p0, p1 in periods:
        inside = [d for d in days if p0 <= d <= p1]
        covered = any(d < p0 for d in days) and bool(inside) and _reaches(days[-1], p1)
        rng = (inside[0], inside[-1]) if inside and not covered else None
        stats = []
        if covered:
            for s in series:
                curve = [(p.session, p.total_value_sek) for p in s.result.equity_curve]
                base = [pt for pt in curve if pt[0] < p0][-1]
                m = value_series_metrics([base, *[pt for pt in curve if p0 <= pt[0] <= p1]])
                stats.append((s.label, m.total_return, m.max_drawdown))
        rows.append(CrisisRow(name, p0, p1, covered, rng, tuple(stats)))
    return tuple(rows)


def run_robustness(
    inputs: BacktestInputs,
    names: Sequence[str],
    *,
    benchmark_symbol: str,
    start: date,
    end: date,
    cash: Decimal,
    cost_config: CostConfig,
    split: date | None = None,
    train_years: int = 5,
    test_years: int = 1,
    grids: Grids = DEFAULT_GRIDS,
) -> RobustnessResult:
    """Raise ValueError for bad windows, strategies or parameters."""
    log.info(
        "robustness crisis/full run %s..%s cash=%s data_snapshot=%s",
        start,
        end,
        cash,
        inputs.data_snapshot,
    )
    ctx = Context(inputs, benchmark_symbol, cash, cost_config)
    full = run_all(
        inputs,
        [StrategySpec(n) for n in names],
        benchmark_symbol=benchmark_symbol,
        start=start,
        end=end,
        cash=cash,
        cost_config=cost_config,
    )
    when = split if split is not None else default_split(inputs.sessions, start, end)
    split_result = out_of_sample_split(ctx, names, start, end, when)
    folds = make_folds(inputs.sessions, start, end, train_years, test_years)
    swept = [n for n in names if n != "buy_and_hold"]
    return RobustnessResult(
        start,
        end,
        cash,
        inputs.data_snapshot,
        train_years,
        test_years,
        grids,
        split_result,
        tuple(
            parameter_sweep(
                ctx, n, grids.get(n, ()), split_result.in_sample, split_result.out_sample
            )
            for n in swept
        ),
        tuple(walk_forward(ctx, n, grids.get(n, ()), folds) for n in swept),
        crisis_breakdown(full),
    )
