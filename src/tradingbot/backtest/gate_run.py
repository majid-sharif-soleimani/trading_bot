"""Run the Phase 3 gate (docs/design/gate-protocol.md): every run, then the verdicts. Pure.

Every trader run is recorded, reconciled and P&L-checked in memory; a failed check raises, so
there is no verdict without clean ledgers. Runs are serial and deterministic. Nothing is stored.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tradingbot.backtest.costs import CostConfig, load_cost_config
from tradingbot.backtest.gate import CANDIDATES, Evidence, RunStats, Verdict, Versus, Windows
from tradingbot.backtest.gate import verdict as judge_levels
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.backtest.metrics import Metrics, annualised
from tradingbot.backtest.multi_run import monitor_config, run_checked, trip_texts
from tradingbot.backtest.multi_traders import engine_trader
from tradingbot.backtest.robustness import (
    MOMENTUM_LOOKBACKS,
    TREND_WINDOWS,
    BenchmarkBars,
    Fold,
    Grids,
    Roll,
    Stage,
    WalkForwardResult,
    default_split,
    make_folds,
    split_windows,
    walk_folds,
)
from tradingbot.backtest.run import check_window, run_benchmark
from tradingbot.risk import RiskConfig
from tradingbot.traders.config import TraderConfig, load_traders

log = logging.getLogger(__name__)

STRESS_FILE = "costs-stress.yaml"
SNAPSHOT_FILE = "snapshot.yaml"
Costs = Literal["base", "stress"]
Limits = Literal["enforced", "monitor"]
ParamItems = tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class GateSpec:
    """The fixed values of the protocol; only tests use others."""

    start: date = date(2011, 1, 3)
    end: date = date(2026, 11, 20)
    cash_levels: tuple[Decimal, ...] = tuple(Decimal(x) for x in (25000, 50000, 100000, 250000))
    headline: Decimal = Decimal(100000)
    train_years: int = 5
    test_years: int = 1
    grids: Grids = field(
        default_factory=lambda: {
            "trend": tuple({"window": w} for w in TREND_WINDOWS),
            "momentum": tuple(
                {"lookback": lb, "top_n": n} for lb, n in product(MOMENTUM_LOOKBACKS, (3, 4))
            ),
        }
    )


@dataclass(frozen=True)
class GateConfigs:
    traders: Mapping[str, tuple[TraderConfig, ...]]  # by file stem, the candidates first
    costs: Mapping[Costs, CostConfig]
    limits: Mapping[Limits, RiskConfig]


def params_text(params: ParamItems) -> str:
    return " ".join(f"{k}={v}" for k, v in params)


class PinnedSnapshot(BaseModel):
    """The committed data snapshot: the label and the last bar day of every gate instrument."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str = Field(min_length=1)
    last_bars: dict[str, date]


class _SnapshotFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: PinnedSnapshot


def load_snapshot(path: Path) -> PinnedSnapshot:
    """Raise ValueError for a bad file; the committed template is one until it is filled in."""
    try:
        return _SnapshotFile.model_validate(yaml.safe_load(path.read_text("utf-8"))).snapshot
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"{path.name}: cannot read file: {type(exc).__name__}") from None
    except ValidationError as exc:
        where = ", ".join(".".join(str(x) for x in e["loc"]) or "file" for e in exc.errors())
        raise ValueError(f"{path.name}: not filled in or invalid: {where}") from None


@dataclass(frozen=True)
class Job:
    """One run; `name` is a traders file stem, or None for the benchmark (without limits)."""

    name: str | None
    params: ParamItems  # of a candidate, the file's own params included; else empty
    window: str
    start: date
    end: date
    cash: Decimal
    costs: Costs
    limits: Limits | None

    @property
    def label(self) -> str:
        what = f"{self.name or 'benchmark'} {params_text(self.params)}".strip()
        limits = f" {self.limits}" if self.limits else ""
        return f"{what}, {self.window}, {self.cash} SEK, {self.costs} costs{limits}"


@dataclass(frozen=True)
class RunRecord:
    metrics: Metrics  # of all capital; at share 1 these are the trader's
    traders: Mapping[str, Metrics | None] = field(default_factory=dict)  # of several traders
    trips: tuple[str, ...] = ()
    shortfall: Decimal | None = None  # the largest of the traders
    reduced_buys: int = 0
    skipped_buys: int = 0
    risk_decisions: Mapping[str, int] = field(default_factory=dict)

    @property
    def stats(self) -> RunStats:
        m = self.metrics
        return RunStats(m.cagr, m.max_drawdown, m.sharpe, self.trips)


@dataclass(frozen=True)
class WalkForward:
    name: str
    cash: Decimal
    limits: Limits
    result: WalkForwardResult
    annualised: Decimal | None
    annualised_benchmark: Decimal | None


@dataclass(frozen=True)
class GateResult:
    spec: GateSpec
    snapshot: PinnedSnapshot
    benchmark: str
    symbols: tuple[str, ...]  # all loaded instruments
    configs: GateConfigs
    windows: Mapping[str, tuple[date, date]]  # full and OOS
    folds: tuple[Fold, ...]
    rolls: tuple[Roll, ...]
    verdicts: tuple[Verdict, ...]
    walk_forward: tuple[WalkForward, ...]
    runs: Mapping[Job, RunRecord]


def load_gate_configs(
    gate_dir: Path, known: list[str], costs: CostConfig, risk: RiskConfig
) -> GateConfigs:
    """Raise ValueError or OSError for bad or missing files."""
    other = (STRESS_FILE, SNAPSHOT_FILE)
    paths = {p.stem: p for p in gate_dir.glob("*.yaml") if p.name not in other}
    if missing := [c for c in CANDIDATES if c not in paths]:
        raise ValueError(f"no gate config for {', '.join(missing)}")
    traders = {}
    for stem in (*CANDIDATES, *sorted(set(paths) - set(CANDIDATES))):
        traders[stem] = tuple(load_traders(paths[stem], known).traders)
        if not all(t.enabled for t in traders[stem]):
            raise ValueError(f"{stem}: every gate trader must be enabled")
    for c in CANDIDATES:
        if [(t.budget_share, t.strategy) for t in traders[c]] != [(Decimal(1), c)]:
            raise ValueError(f"{c}: a candidate is one {c} trader with share 1")
    return GateConfigs(
        traders,
        {"base": costs, "stress": load_cost_config(gate_dir / STRESS_FILE)},
        {"enforced": risk, "monitor": monitor_config(risk)},
    )


class _Gate:
    def __init__(
        self, inputs: BacktestInputs, benchmark: str, configs: GateConfigs, spec: GateSpec
    ) -> None:
        self.inputs, self.benchmark, self.configs, self.spec = inputs, benchmark, configs, spec
        check_window(inputs, benchmark, spec.start, spec.end)
        bars = BenchmarkBars(benchmark, frozenset(b.day for b in inputs.bars[benchmark]))
        days = [d for d in inputs.sessions if spec.start <= d <= spec.end]
        split = default_split(days, spec.start, spec.end)
        _, oos, rolls = split_windows(days, spec.start, spec.end, split, bars)
        self.windows = {"full": (days[0], days[-1]), "OOS": oos}
        self.folds = make_folds(days, spec.start, spec.end, spec.train_years, spec.test_years, bars)
        self.rolls = (*rolls, *(r for f in self.folds for r in f.rolls))
        self.runs: dict[Job, RunRecord] = {}
        self.walks: list[WalkForward] = []

    def run(self, job: Job) -> RunRecord:
        """Each distinct run is done once."""
        if job not in self.runs:
            log.info("gate: %s", job.label)
            try:
                self.runs[job] = self.simulate(job)
            except (ValueError, RuntimeError, ArithmeticError) as exc:
                raise ValueError(f"{job.label} {job.start}..{job.end}: {exc}") from exc
        return self.runs[job]

    def simulate(self, job: Job) -> RunRecord:
        costs = self.configs.costs[job.costs]
        if job.name is None or job.limits is None:
            return RunRecord(
                run_benchmark(
                    self.inputs,
                    self.benchmark,
                    start=job.start,
                    end=job.end,
                    cash=job.cash,
                    cost_config=costs,
                ).metrics
            )
        configs = self.configs.traders[job.name]
        if job.params:
            configs = tuple(c.model_copy(update={"params": dict(job.params)}) for c in configs)
        out = run_checked(
            self.inputs,
            [engine_trader(c, job.start, job.end) for c in configs],
            self.configs.limits[job.limits],
            benchmark_symbol=self.benchmark,
            run_id="gate",
            start=job.start,
            end=job.end,
            cash=job.cash,
            cost_config=costs,
        )
        rep = out.report
        shortfalls = [s for t in rep.traders.values() if (s := t.shortfall_share) is not None]
        return RunRecord(
            rep.system,
            {t: r.metrics for t, r in rep.traders.items()} if len(configs) > 1 else {},
            trip_texts(out.result),
            max(shortfalls, default=None),
            sum(t.reduced_buys for t in rep.traders.values()),
            sum(t.skipped_buys for t in rep.traders.values()),
            dict(sorted((f"{r.name}/{a.name}", n) for (r, a), n in rep.risk_decisions.items())),
        )

    def params(self, name: str, point: Mapping[str, Any] | None = None) -> ParamItems:
        """A candidate's params, with a grid point on top."""
        if name not in CANDIDATES:
            return ()
        (config,) = self.configs.traders[name]
        return tuple(sorted({**config.params, **(point or {})}.items()))

    def evidence(self, name: str, cash: Decimal, limits: Limits) -> Evidence:
        shortfalls: dict[str, Decimal | None] = {}
        other_trips: dict[str, tuple[str, ...]] = {}
        base = self.params(name)

        def note(job: Job) -> RunRecord:
            record = self.run(job)
            shortfalls[job.label] = record.shortfall
            # A grid point equal to the base params is the base run itself (`run` does it once),
            # so it counts under criterion 7 and not as another run.
            in_criterion_7 = (
                job.window in self.windows and job.params == base and job.costs == "base"
            )
            if not in_criterion_7:
                other_trips[job.label] = record.trips
            return record

        def one(params: ParamItems, window: str, days: tuple[date, date], costs: Costs) -> Versus:
            job = Job(name, params, window, *days, cash, costs, limits)
            bench = self.run(Job(None, (), window, *days, cash, costs, None))
            return Versus(note(job).stats, bench.stats)

        def both(params: ParamItems, costs: Costs) -> Windows:
            return Windows(*(one(params, w, days, costs) for w, days in self.windows.items()))

        if name not in CANDIDATES:  # reported only: base runs, no grid, walk-forward or stress
            return Evidence(name, cash, both(base, "base"), True, shortfalls=shortfalls)
        points = self.spec.grids[name]
        walk = self.walk(name, cash, limits)
        for f in walk.result.folds:
            for p in points:
                note(self.fold_job(name, p, f.fold.train, "train", cash, limits))
            note(self.fold_job(name, f.chosen, f.fold.test, "test", cash, limits))
        return Evidence(
            name,
            cash,
            both(base, "base"),
            True,  # `run_checked` raises unless every ledger check is clean
            grid=tuple((params_text(p), both(p, "base")) for p in self.grid(name)),
            expected_grid=tuple(params_text(self.params(name, p)) for p in points),
            base_label=params_text(base),
            walk_forward=(walk.annualised, walk.annualised_benchmark),
            stress=both(base, "stress"),
            shortfalls=shortfalls,
            other_trips=other_trips,
        )

    def grid(self, name: str) -> list[ParamItems]:
        return [self.params(name, p) for p in self.spec.grids[name]]

    def fold_job(
        self,
        name: str | None,
        point: Mapping[str, Any],
        days: tuple[date, date],
        stage: Stage,
        cash: Decimal,
        limits: Limits | None,
    ) -> Job:
        params = self.params(name, point) if name else ()
        return Job(name, params, f"fold {stage} {days[0]}..{days[1]}", *days, cash, "base", limits)

    def walk(self, name: str, cash: Decimal, limits: Limits) -> WalkForward:
        result = walk_folds(
            name,
            self.spec.grids[name],
            self.folds,
            lambda p, days, stage: (
                self.run(self.fold_job(name, p, days, stage, cash, limits)).metrics
            ),
            lambda days: self.run(self.fold_job(None, {}, days, "test", cash, None)).metrics,
        )
        span = (self.folds[-1].test[1] - self.folds[0].test[0]).days if self.folds else 0

        def yearly(chained: Decimal | None) -> Decimal | None:
            return None if chained is None else annualised(chained, span)

        self.walks.append(
            WalkForward(
                name, cash, limits, result,
                yearly(result.chained_return), yearly(result.chained_benchmark),
            )
        )  # fmt: skip
        return self.walks[-1]


def gate_instruments(configs: GateConfigs, benchmark: str) -> set[str]:
    return {s for ts in configs.traders.values() for t in ts for s in t.universe} | {benchmark}


def snapshot_text(inputs: BacktestInputs, benchmark: str, configs: GateConfigs) -> str:
    """The loaded data in the shape of `snapshot.yaml`."""
    used = gate_instruments(configs, benchmark)
    last = {i.symbol: inputs.bars[i.symbol][-1].day for i in inputs.instruments}
    lines = [f"    {s}: {day}\n" for s, day in last.items() if s in used]
    return f'snapshot:\n  label: "{inputs.data_snapshot}"\n  last_bars:\n' + "".join(lines)


def run_gate(
    inputs: BacktestInputs,
    benchmark: str,
    configs: GateConfigs,
    *,
    snapshot: PinnedSnapshot,
    spec: GateSpec,
) -> GateResult:
    """Raise ValueError before any run if the data is not the pinned snapshot."""
    if inputs.data_snapshot != snapshot.label:
        raise ValueError(
            f"loaded data snapshot {inputs.data_snapshot} is not the pinned {snapshot.label}"
        )
    if inputs.last_price_day < spec.end:
        raise ValueError(f"stored data ends on {inputs.last_price_day}, before {spec.end}")
    used = gate_instruments(configs, benchmark)
    if used != set(snapshot.last_bars):
        raise ValueError(f"the pinned last bars must be of exactly {', '.join(sorted(used))}")
    for symbol, day in sorted(snapshot.last_bars.items()):
        last = inputs.bars[symbol][-1].day
        if last != day:
            raise ValueError(f"the last bar of {symbol} is on {last}, pinned is {day}")
    gate = _Gate(inputs, benchmark, configs, spec)
    verdicts = tuple(
        judge_levels(
            name,
            {c: gate.evidence(name, c, "enforced") for c in spec.cash_levels},
            {c: gate.evidence(name, c, "monitor") for c in spec.cash_levels},
            headline=spec.headline,
        )
        for name in configs.traders
    )
    return GateResult(
        spec,
        snapshot,
        benchmark,
        tuple(i.symbol for i in inputs.instruments),
        configs,
        gate.windows,
        tuple(gate.folds),
        gate.rolls,
        verdicts,
        tuple(gate.walks),
        gate.runs,
    )
