"""Command-line entry point: wiring only (settings, engine, sources, clock)."""

import json
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tradingbot.backtest.costs import CostConfig, load_cost_config
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.inputs import BacktestInputs, load_inputs
from tradingbot.backtest.report import render_report
from tradingbot.backtest.robustness import run_robustness
from tradingbot.backtest.robustness_report import render_robustness_report
from tradingbot.backtest.run import BacktestRun, StrategySpec, run_all
from tradingbot.data.quality import (
    DEFAULT_JUMP_THRESHOLD,
    DEFAULT_REPORT_PATH,
    QualityReport,
    build_report,
    console_summary,
    write_report,
)
from tradingbot.data.riksbank import RiksbankFxSource
from tradingbot.data.sync import SessionFactory, SyncSummary, sync_all
from tradingbot.data.universe import DEFAULT_UNIVERSE_PATH, UniverseError, load_universe
from tradingbot.data.yahoo import YahooPriceSource
from tradingbot.db import database_url, make_engine, resolve_password
from tradingbot.settings import load_settings
from tradingbot.strategies.registry import STRATEGY_NAMES

log = logging.getLogger(__name__)
SETTINGS_PATH = Path("config/settings.yaml")

app = typer.Typer(help="Trading bot command line.", no_args_is_help=True)
data_app = typer.Typer(help="Market data commands.", no_args_is_help=True)
app.add_typer(data_app, name="data")

ReportOpt = Annotated[Path, typer.Option("--report", help="Markdown report output path.")]
StrictOpt = Annotated[bool, typer.Option("--strict", help="Exit non-zero if findings exist.")]
ThresholdOpt = Annotated[
    Decimal, typer.Option("--jump-threshold", help="Outlier jump threshold (0.25 = 25%).")
]


def _session_factory() -> SessionFactory:
    settings = load_settings(SETTINGS_PATH)
    logging.basicConfig(level=settings.log_level)
    engine = make_engine(database_url(settings, resolve_password(settings)))
    factory: sessionmaker[Session] = sessionmaker(engine)
    return factory


def _run_quality(
    factory: SessionFactory, report_path: Path, threshold: Decimal, strict: bool
) -> QualityReport:
    with factory() as session:
        report = build_report(session, date.today(), threshold)
    write_report(report, report_path)
    typer.echo(console_summary(report))
    typer.echo(f"Report written to {report_path}")
    if strict and report.findings:
        raise typer.Exit(1)
    return report


def _echo_sync(summary: SyncSummary) -> None:
    for i in summary.instruments:
        typer.echo(
            f"{i.symbol}: {i.written} rows written, {i.revised} revised,"
            f" {i.dropped} filler dropped, {i.deleted} deleted"
        )
    for p in summary.pairs:
        typer.echo(f"{p.base}/{p.quote}: {p.written} rows written")
    for failure in summary.failures:
        typer.echo(f"FAILED {failure}", err=True)


@data_app.command()
def sync(
    universe: Annotated[Path, typer.Option("--universe", help="Universe YAML file.")] = (
        DEFAULT_UNIVERSE_PATH
    ),
    report: ReportOpt = DEFAULT_REPORT_PATH,
    jump_threshold: ThresholdOpt = DEFAULT_JUMP_THRESHOLD,
    strict: StrictOpt = False,
) -> None:
    """Sync instruments, prices and FX rates, then write the data-quality report."""
    try:
        entries = load_universe(universe)
    except UniverseError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    factory = _session_factory()
    summary = sync_all(factory, entries, YahooPriceSource(), RiksbankFxSource(), date.today())
    _echo_sync(summary)
    try:
        _run_quality(factory, report, jump_threshold, strict)
    except typer.Exit:
        raise typer.Exit(1) from None
    if not summary.ok:
        raise typer.Exit(1)


@data_app.command()
def quality(
    report: ReportOpt = DEFAULT_REPORT_PATH,
    jump_threshold: ThresholdOpt = DEFAULT_JUMP_THRESHOLD,
    strict: StrictOpt = False,
) -> None:
    """Write the data-quality report from stored data."""
    _run_quality(_session_factory(), report, jump_threshold, strict)


DEFAULT_BACKTEST_REPORT = Path("reports/backtest.html")
DEFAULT_COSTS_PATH = Path("config/costs.yaml")
DEFAULT_START = "2011-01-03"


def _fail(message: str, code: int = 2) -> typer.Exit:
    log.error("backtest failed: %s", message)
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(code)


def _parse_day(label: str, value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise _fail(f"{label} must be a date as YYYY-MM-DD, got {value!r}") from None


def _parse_params(raw: str | None) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        parsed = json.loads(raw, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise _fail(f"--params is not valid JSON: {exc}") from None
    if not isinstance(parsed, dict):
        raise _fail("--params must be a JSON object")
    return parsed


def _load_run_inputs(
    universe: Path, costs: Path, chosen: list[str] | None, end_day: date | None
) -> tuple[BacktestInputs, str, CostConfig, date]:
    """Load universe, costs and stored data; return the end day clamped to the stored data."""
    try:
        entries = load_universe(universe)
        cost_config = load_cost_config(costs)
    except (UniverseError, OSError, ValueError) as exc:
        raise _fail(f"{type(exc).__name__}: {exc}") from None
    benchmark = next((e.instrument.symbol for e in entries if e.benchmark), None)
    if benchmark is None:
        raise _fail("universe has no benchmark entry")
    unknown = sorted(set(chosen or []) - {e.instrument.symbol for e in entries})
    if unknown:
        raise _fail(f"--symbols not in the universe: {', '.join(unknown)}")
    try:
        with _session_factory()() as session:
            inputs = load_inputs(session, entries, end_day)
    except SQLAlchemyError as exc:
        raise _fail(f"database error while loading data: {type(exc).__name__}", 1) from None
    except ValueError as exc:
        raise _fail(str(exc), 1) from None
    if end_day is None:
        end_day = inputs.last_price_day
    elif end_day > inputs.last_price_day:
        log.warning(
            "--end %s is after the last stored price day; using %s", end_day, inputs.last_price_day
        )
        end_day = inputs.last_price_day
    return inputs, benchmark, cost_config, end_day


def _echo_backtest(run: BacktestRun) -> None:
    def pct(x: Decimal | None) -> str:
        return "n/a" if x is None else f"{x * 100:.2f}%"

    for s in (*run.strategies, run.benchmark):
        m = s.metrics
        sharpe = "n/a" if m.sharpe is None else f"{m.sharpe:.2f}"
        typer.echo(f"{s.label}: CAGR {pct(m.cagr)}, max DD {pct(m.max_drawdown)}, Sharpe {sharpe}")


@app.command()
def backtest(
    strategy: Annotated[
        list[str] | None,
        typer.Option("--strategy", help=f"Strategy ({'|'.join(STRATEGY_NAMES)}); repeatable."),
    ] = None,
    start: Annotated[str, typer.Option("--start", help="First session (YYYY-MM-DD).")] = (
        DEFAULT_START
    ),
    end: Annotated[
        str | None, typer.Option("--end", help="Last session; default latest stored price day.")
    ] = None,
    cash: Annotated[Decimal, typer.Option("--cash", help="Initial cash in SEK.")] = Decimal(
        "100000"
    ),
    schedule: Annotated[
        str | None, typer.Option("--schedule", help="once|daily|weekly|monthly override.")
    ] = None,
    symbols: Annotated[
        str | None, typer.Option("--symbols", help="Comma list; default non-benchmark universe.")
    ] = None,
    params: Annotated[
        str | None, typer.Option("--params", help="JSON object; needs a single --strategy.")
    ] = None,
    universe: Annotated[Path, typer.Option("--universe", help="Universe YAML file.")] = (
        DEFAULT_UNIVERSE_PATH
    ),
    costs: Annotated[Path, typer.Option("--costs", help="Cost config YAML.")] = DEFAULT_COSTS_PATH,
    out: Annotated[Path, typer.Option("--out", help="HTML report path.")] = (
        DEFAULT_BACKTEST_REPORT
    ),
) -> None:
    """Backtest strategies against the benchmark from stored data and write an HTML report."""
    names = strategy or list(STRATEGY_NAMES)
    bad = [n for n in names if n not in STRATEGY_NAMES]
    if bad:
        raise _fail(f"unknown strategy {bad[0]!r}; known: {', '.join(STRATEGY_NAMES)}")
    if params is not None and len(names) != 1:
        raise _fail("--params needs exactly one --strategy")
    if cash <= 0:
        raise _fail("--cash must be positive")
    try:
        sched = Schedule(schedule) if schedule else None
    except ValueError:
        raise _fail(f"unknown schedule {schedule!r}; known: once, daily, weekly, monthly") from None
    start_day = _parse_day("--start", start)
    end_day = _parse_day("--end", end) if end else None
    if end_day is not None and start_day > end_day:
        raise _fail("--start must not be after --end")
    chosen = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
    parsed = _parse_params(params)
    inputs, benchmark, cost_config, end_day = _load_run_inputs(universe, costs, chosen, end_day)
    log.info(
        "backtest %s %s..%s cash=%s schedule=%s symbols=%s params=%s data_snapshot=%s",
        names,
        start_day,
        end_day,
        cash,
        schedule,
        chosen,
        parsed,
        inputs.data_snapshot,
    )
    try:
        specs = [StrategySpec(n, parsed, sched, chosen) for n in names]
        run = run_all(
            inputs,
            specs,
            benchmark_symbol=benchmark,
            start=start_day,
            end=end_day,
            cash=cash,
            cost_config=cost_config,
        )
    except ValueError as exc:
        raise _fail(str(exc), 1) from None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_report(run, cost_file=costs.name), encoding="utf-8")
    except OSError as exc:
        raise _fail(f"cannot write report {out}: {exc.strerror}", 1) from None
    _echo_backtest(run)
    typer.echo(f"Report written to {out}")


DEFAULT_ROBUSTNESS_REPORT = Path("reports/robustness.html")


@app.command()
def robustness(
    strategy: Annotated[
        list[str] | None,
        typer.Option("--strategy", help=f"Strategy ({'|'.join(STRATEGY_NAMES)}); repeatable."),
    ] = None,
    start: Annotated[str, typer.Option("--start", help="First session (YYYY-MM-DD).")] = (
        DEFAULT_START
    ),
    end: Annotated[
        str | None, typer.Option("--end", help="Last session; default latest stored price day.")
    ] = None,
    cash: Annotated[Decimal, typer.Option("--cash", help="Initial cash in SEK.")] = Decimal(
        "100000"
    ),
    split: Annotated[
        str | None, typer.Option("--split", help="First out-of-sample session; default 70%.")
    ] = None,
    train_years: Annotated[
        int, typer.Option("--train-years", help="Walk-forward train years.")
    ] = 5,
    test_years: Annotated[int, typer.Option("--test-years", help="Walk-forward test years.")] = 1,
    universe: Annotated[Path, typer.Option("--universe", help="Universe YAML file.")] = (
        DEFAULT_UNIVERSE_PATH
    ),
    costs: Annotated[Path, typer.Option("--costs", help="Cost config YAML.")] = DEFAULT_COSTS_PATH,
    out: Annotated[Path, typer.Option("--out", help="HTML report path.")] = (
        DEFAULT_ROBUSTNESS_REPORT
    ),
) -> None:
    """Out-of-sample split, parameter sweep, walk-forward and crisis periods as an HTML report."""
    names = strategy or ["trend", "momentum"]
    bad = [n for n in names if n not in STRATEGY_NAMES]
    if bad:
        raise _fail(f"unknown strategy {bad[0]!r}; known: {', '.join(STRATEGY_NAMES)}")
    if cash <= 0:
        raise _fail("--cash must be positive")
    if train_years < 1 or test_years < 1:
        raise _fail("--train-years and --test-years must be at least 1")
    start_day = _parse_day("--start", start)
    end_day = _parse_day("--end", end) if end else None
    split_day = _parse_day("--split", split) if split else None
    if end_day is not None and start_day > end_day:
        raise _fail("--start must not be after --end")
    inputs, benchmark, cost_config, end_day = _load_run_inputs(universe, costs, None, end_day)
    log.info(
        "robustness %s %s..%s cash=%s split=%s train=%s test=%s data_snapshot=%s",
        names,
        start_day,
        end_day,
        cash,
        split_day,
        train_years,
        test_years,
        inputs.data_snapshot,
    )
    try:
        res = run_robustness(
            inputs,
            names,
            benchmark_symbol=benchmark,
            start=start_day,
            end=end_day,
            cash=cash,
            cost_config=cost_config,
            split=split_day,
            train_years=train_years,
            test_years=test_years,
        )
    except ValueError as exc:
        raise _fail(str(exc), 1) from None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_robustness_report(res, cost_file=costs.name), encoding="utf-8")
    except OSError as exc:
        raise _fail(f"cannot write report {out}: {exc.strerror}", 1) from None
    sp = res.split
    typer.echo(f"Out-of-sample split at {sp.split}: {len(sp.rows)} series compared")
    typer.echo(f"Parameter sweep: {sum(len(s.points) for s in res.sweeps)} grid points")
    typer.echo(f"Walk-forward: {sum(len(w.folds) for w in res.walk_forward)} folds")
    typer.echo(f"Crisis periods: {sum(c.covered for c in res.crisis)} of {len(res.crisis)} covered")
    typer.echo(f"Report written to {out}")
