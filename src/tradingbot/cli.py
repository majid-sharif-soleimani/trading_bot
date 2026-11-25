"""Command-line entry point: wiring only (settings, engine, sources, clock)."""

import json
import logging
import subprocess
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tradingbot.backtest.costs import CostConfig, load_cost_config
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.gate_report import render_json, render_markdown, verdict_lines
from tradingbot.backtest.gate_run import (
    SNAPSHOT_FILE,
    GateSpec,
    load_gate_configs,
    load_snapshot,
    run_gate,
    snapshot_text,
)
from tradingbot.backtest.inputs import BacktestInputs, load_inputs
from tradingbot.backtest.multi_html import echo_lines, render_multi_report
from tradingbot.backtest.multi_run import (
    MultiConfigError,
    RunIdTooLongError,
    default_run_id,
    run_multi,
    traded_symbols,
)
from tradingbot.backtest.multi_store import StoreError, check_not_stored, store_run
from tradingbot.backtest.report import render_report
from tradingbot.backtest.robustness import run_robustness
from tradingbot.backtest.robustness_report import render_robustness_report
from tradingbot.backtest.run import BacktestRun, StrategySpec, run_all
from tradingbot.backtest.supplemental import load_supplemental_dividends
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
from tradingbot.data.tables import InstrumentRow
from tradingbot.data.universe import (
    DEFAULT_UNIVERSE_PATH,
    UniverseEntry,
    UniverseError,
    load_universe,
)
from tradingbot.data.yahoo import YahooPriceSource
from tradingbot.db import database_url, make_engine, resolve_password
from tradingbot.risk.config import RiskConfigError, load_risk_config
from tradingbot.settings import load_settings
from tradingbot.strategies.registry import STRATEGY_NAMES
from tradingbot.traders.config import TraderConfigError, load_traders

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
DEFAULT_SUPPLEMENTAL_PATH = Path("config/supplemental_dividends.yaml")
DEFAULT_RISK_PATH = Path("config/risk.yaml")
DEFAULT_START = "2011-01-03"


def _fail(message: str, code: int = 2, command: str = "backtest") -> typer.Exit:
    log.error("%s failed: %s", command, message)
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


def _known_symbols(entries: list[UniverseEntry]) -> set[str]:
    """Symbols a supplemental dividend may name.

    Reads the default universe as well as the run's entries: a known symbol that is not loaded
    in this run is ignored by load_inputs, anything else is a typo.
    """
    known = {e.instrument.symbol for e in entries}
    return known | {e.instrument.symbol for e in load_universe(DEFAULT_UNIVERSE_PATH)}


def _load_run_inputs(
    universe: Path,
    costs: Path,
    chosen: list[str] | None,
    end_day: date | None,
    *,
    entries: list[UniverseEntry] | None = None,
    factory: SessionFactory | None = None,
    command: str = "backtest",
) -> tuple[BacktestInputs, str, CostConfig, date]:
    """Load universe, costs and stored data; return the end day clamped to the stored data."""
    try:
        entries = entries if entries is not None else load_universe(universe)
        cost_config = load_cost_config(costs)
        supplemental = load_supplemental_dividends(
            DEFAULT_SUPPLEMENTAL_PATH, _known_symbols(entries)
        )
    except (UniverseError, OSError, ValueError) as exc:
        raise _fail(f"{type(exc).__name__}: {exc}", command=command) from None
    benchmark = next((e.instrument.symbol for e in entries if e.benchmark), None)
    if benchmark is None:
        raise _fail("universe has no benchmark entry", command=command)
    unknown = sorted(set(chosen or []) - {e.instrument.symbol for e in entries})
    if unknown:
        raise _fail(f"--symbols not in the universe: {', '.join(unknown)}", command=command)
    try:
        with (factory or _session_factory())() as session:
            inputs = load_inputs(session, entries, end_day, supplemental)
    except SQLAlchemyError as exc:
        msg = f"database error while loading data: {type(exc).__name__}"
        raise _fail(msg, 1, command) from None
    except ValueError as exc:
        raise _fail(str(exc), 1, command) from None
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
    symbols: Annotated[
        str | None, typer.Option("--symbols", help="Comma list; default non-benchmark universe.")
    ] = None,
    risk: Annotated[Path, typer.Option("--risk", help="Risk limits YAML file (enforced).")] = (
        DEFAULT_RISK_PATH
    ),
    universe: Annotated[Path, typer.Option("--universe", help="Universe YAML file.")] = (
        DEFAULT_UNIVERSE_PATH
    ),
    costs: Annotated[Path, typer.Option("--costs", help="Cost config YAML.")] = DEFAULT_COSTS_PATH,
    out: Annotated[Path, typer.Option("--out", help="HTML report path.")] = (
        DEFAULT_ROBUSTNESS_REPORT
    ),
) -> None:
    """Out-of-sample split, parameter sweep, walk-forward and crisis periods as an HTML report.

    Every strategy run is one trader with share 1 under the enforced risk limits.
    """
    names = strategy or ["trend", "momentum"]
    bad = [n for n in names if n not in STRATEGY_NAMES]
    if bad:
        raise _fail(f"unknown strategy {bad[0]!r}; known: {', '.join(STRATEGY_NAMES)}")
    if not _whole_cents(cash):
        raise _fail("--cash must be positive, finite and in whole cents")
    if train_years < 1 or test_years < 1:
        raise _fail("--train-years and --test-years must be at least 1")
    start_day = _parse_day("--start", start)
    end_day = _parse_day("--end", end) if end else None
    split_day = _parse_day("--split", split) if split else None
    if end_day is not None and start_day > end_day:
        raise _fail("--start must not be after --end")
    chosen = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
    try:
        risk_config = load_risk_config(risk)
    except RiskConfigError as exc:
        raise _fail(str(exc)) from None
    inputs, benchmark, cost_config, end_day = _load_run_inputs(universe, costs, chosen, end_day)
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
            risk=risk_config,
            symbols=chosen,
            split=split_day,
            train_years=train_years,
            test_years=test_years,
        )
    except ValueError as exc:
        raise _fail(str(exc), 1) from None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        html = render_robustness_report(res, cost_file=costs.name, risk_file=risk.name)
        out.write_text(html, encoding="utf-8")
    except OSError as exc:
        raise _fail(f"cannot write report {out}: {exc.strerror}", 1) from None
    sp = res.split
    typer.echo(f"Out-of-sample split at {sp.split}: {len(sp.rows)} series compared")
    typer.echo(f"Parameter sweep: {sum(len(s.points) for s in res.sweeps)} grid points")
    typer.echo(f"Walk-forward: {sum(len(w.folds) for w in res.walk_forward)} folds")
    typer.echo(f"Crisis periods: {sum(c.covered for c in res.crisis)} of {len(res.crisis)} covered")
    typer.echo(f"Report written to {out}")


DEFAULT_MULTI_REPORT = Path("reports/multi_backtest.html")
DEFAULT_TRADERS_PATH = Path("config/traders.yaml")


def _multi_fail(message: str, code: int = 2) -> typer.Exit:
    return _fail(message, code, "multi-backtest")


def _stored_ids(
    factory: SessionFactory, symbols: list[str], inputs: BacktestInputs, run_id: str
) -> dict[str, int]:
    """For `--store`, before simulating: the run id is unused and the instruments are stored."""
    wanted = {i.symbol: i.exchange for i in inputs.instruments if i.symbol in symbols}
    try:
        with factory() as session:
            rows = session.execute(
                select(InstrumentRow.id, InstrumentRow.symbol, InstrumentRow.exchange)
            )
            found = {r.symbol: r.id for r in rows if wanted.get(r.symbol) == r.exchange}
            check_not_stored(session, run_id)
    except SQLAlchemyError as exc:
        raise _multi_fail(
            f"database error while checking --store: {type(exc).__name__}", 1
        ) from None
    except ValueError as exc:
        raise _multi_fail(str(exc), 1) from None
    if missing := sorted(set(wanted) - set(found)):
        raise _multi_fail(f"instruments not stored: {', '.join(missing)}", 1)
    return found


def _whole_cents(x: Decimal) -> bool:
    exp = x.normalize().as_tuple().exponent if x.is_finite() else 0
    return x.is_finite() and x > 0 and isinstance(exp, int) and exp >= -2


@app.command("multi-backtest")
def multi_backtest(
    traders: Annotated[Path, typer.Option("--traders", help="Traders YAML file.")] = (
        DEFAULT_TRADERS_PATH
    ),
    risk: Annotated[Path, typer.Option("--risk", help="Risk limits YAML file.")] = (
        DEFAULT_RISK_PATH
    ),
    start: Annotated[str, typer.Option("--start", help="First session (YYYY-MM-DD).")] = (
        DEFAULT_START
    ),
    end: Annotated[
        str | None, typer.Option("--end", help="Last session; default latest stored price day.")
    ] = None,
    cash: Annotated[Decimal, typer.Option("--cash", help="Initial cash in SEK.")] = Decimal(
        "100000"
    ),
    universe: Annotated[Path, typer.Option("--universe", help="Universe YAML file.")] = (
        DEFAULT_UNIVERSE_PATH
    ),
    costs: Annotated[Path, typer.Option("--costs", help="Cost config YAML.")] = DEFAULT_COSTS_PATH,
    out: Annotated[Path, typer.Option("--out", help="HTML report path.")] = DEFAULT_MULTI_REPORT,
    run_id: Annotated[
        str | None, typer.Option("--run-id", help="Run id; default a hash of the experiment.")
    ] = None,
    store: Annotated[
        bool, typer.Option("--store", help="Store the enforced run in the database.")
    ] = False,
) -> None:
    """Multi-trader backtest: enforced limits (headline) and a monitor run, as an HTML report."""
    if not _whole_cents(cash):
        raise _multi_fail("--cash must be positive, finite and in whole cents")
    start_day = _parse_day("--start", start)
    end_day = _parse_day("--end", end) if end else None
    if end_day is not None and start_day > end_day:
        raise _multi_fail("--start must not be after --end")
    try:
        entries = load_universe(universe)
        configs = load_traders(traders, [e.instrument.symbol for e in entries]).traders
        risk_config = load_risk_config(risk)
    except (UniverseError, TraderConfigError, RiskConfigError, OSError, ValueError) as exc:
        raise _multi_fail(f"{type(exc).__name__}: {exc}") from None
    if not any(c.enabled for c in configs):
        raise _multi_fail("no enabled traders in the traders file")
    factory = _session_factory()
    inputs, benchmark, cost_config, end_day = _load_run_inputs(
        universe, costs, None, end_day, entries=entries, factory=factory, command="multi-backtest"
    )
    rid = run_id or default_run_id(
        start=start_day,
        end=end_day,
        cash=cash,
        traders=configs,
        risk=risk_config,
        costs=cost_config,
        benchmark_symbol=benchmark,
        data_snapshot=inputs.data_snapshot,
    )
    symbols = traded_symbols(configs)
    ids = _stored_ids(factory, symbols, inputs, rid) if store else None
    log.info("multi-backtest %s %s..%s cash=%s store=%s", rid, start_day, end_day, cash, store)
    files = {
        "Traders": traders.name,
        "Risk": risk.name,
        "Universe": universe.name,
        "Cost config": costs.name,
    }
    try:
        bt = run_multi(
            inputs, configs, risk_config, benchmark_symbol=benchmark, run_id=rid,
            start=start_day, end=end_day, cash=cash, cost_config=cost_config, instrument_ids=ids,
        )  # fmt: skip
        html = render_multi_report(bt, run_id=rid, files=files)
    except RunIdTooLongError as exc:
        hint = "" if run_id else "; pass a shorter --run-id or shorten the trader ids"
        raise _multi_fail(f"{exc}{hint}") from None
    except MultiConfigError as exc:
        raise _multi_fail(str(exc)) from None
    except (ValueError, RuntimeError, ArithmeticError) as exc:
        raise _multi_fail(str(exc), 1) from None
    if store:
        try:
            with factory() as session, session.begin():
                store_run(session, bt.enforced.result, bt.instrument_ids, bt.market)
        except SQLAlchemyError as exc:
            raise _multi_fail(
                f"cannot store run {rid}: database error {type(exc).__name__}", 1
            ) from None
        except StoreError as exc:
            cause = type(exc.__cause__).__name__
            raise _multi_fail(f"cannot store run {rid}: {exc} ({cause})", 1) from None
        except (ValueError, RuntimeError) as exc:
            raise _multi_fail(f"cannot store run {rid}: {exc}", 1) from None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")
    except OSError as exc:
        stored = f"; run {rid} was stored" if store else ""
        raise _multi_fail(f"cannot write report {out}: {exc.strerror}{stored}", 1) from None
    for line in echo_lines(bt):
        typer.echo(line)
    typer.echo(f"Report written to {out}")


REPO_ROOT = Path(__file__).resolve().parents[2]
GATE_DIR = Path("config/gate")
GATE_SPEC = GateSpec()
DEFAULT_GATE_OUT = Path("reports/gate")


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _clean_commit() -> str:
    """The commit this code and the configs (read relative to the cwd) are at.

    Raises ValueError if it is unknown or anything differs from it: tracked files anywhere,
    untracked files under src/ and config/ (reports and local notes may be untracked), or a gate
    config that is not tracked, also if git ignores it.
    """
    if Path.cwd().resolve() != REPO_ROOT:
        raise ValueError("run the gate from the root of the repository")
    try:
        commit = _git("rev-parse", "--verify", "HEAD")
        # Without untracked files: staged and unstaged changes of tracked files only.
        changed = _git("status", "--porcelain", "--untracked-files=no")
        # Ignored files (caches) are left out, hence the check of the gate configs below.
        changed += _git("ls-files", "--others", "--exclude-standard", "--", "src", "config")
        tracked = _git("ls-files", "-z", "--", GATE_DIR.as_posix()).split("\0")
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"the git commit is unknown: {type(exc).__name__}") from None
    read = {p.relative_to(REPO_ROOT).as_posix() for p in (REPO_ROOT / GATE_DIR).glob("*.yaml")}
    if hidden := sorted(read - set(tracked)):
        raise ValueError(f"gate configs that git does not track: {', '.join(hidden)}")
    if changed:
        raise ValueError("the working tree differs from its commit; commit the changes first")
    return commit


@app.command()
def gate(
    snapshot: Annotated[
        str | None,
        typer.Option("--snapshot", help="Snapshot label as in config/gate/snapshot.yaml."),
    ] = None,
    show_snapshot: Annotated[
        bool,
        typer.Option("--show-snapshot", help="Only print the stored data as snapshot.yaml."),
    ] = False,
    out: Annotated[Path, typer.Option("--out", help="Directory for gate.json and gate.md.")] = (
        DEFAULT_GATE_OUT
    ),
) -> None:
    """Run the Phase 3 gate (docs/design/gate-protocol.md) and write gate.json and gate.md.

    Window, cash levels, grids and configs are fixed. Exits 0 for any verdict, 1 if it cannot run,
    also if the working tree is not exactly a commit or snapshot.yaml is not filled in.
    --show-snapshot loads the data and runs nothing.
    """
    if show_snapshot == (snapshot is not None):
        raise _fail("give exactly one of --snapshot and --show-snapshot", command="gate")
    commit, pinned = "", None
    if not show_snapshot:
        try:
            commit, pinned = _clean_commit(), load_snapshot(GATE_DIR / SNAPSHOT_FILE)
        except ValueError as exc:
            raise _fail(str(exc), 1, "gate") from None
        if snapshot != pinned.label:
            raise _fail(f"--snapshot {snapshot} is not the committed {pinned.label}", 1, "gate")
    try:
        entries = load_universe(DEFAULT_UNIVERSE_PATH)
        configs = load_gate_configs(
            GATE_DIR,
            [e.instrument.symbol for e in entries],
            load_cost_config(DEFAULT_COSTS_PATH),
            load_risk_config(DEFAULT_RISK_PATH),
        )
    except (OSError, ValueError) as exc:
        raise _fail(f"{type(exc).__name__}: {exc}", command="gate") from None
    inputs, benchmark, _, _ = _load_run_inputs(
        DEFAULT_UNIVERSE_PATH, DEFAULT_COSTS_PATH, None, GATE_SPEC.end, entries=entries,
        command="gate",
    )  # fmt: skip
    if pinned is None:
        typer.echo(snapshot_text(inputs, benchmark, configs), nl=False)
        return
    try:
        res = run_gate(inputs, benchmark, configs, snapshot=pinned, spec=GATE_SPEC)
    except (ValueError, RuntimeError, ArithmeticError) as exc:
        raise _fail(str(exc), 1, "gate") from None
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / "gate.json").write_text(render_json(res, git_commit=commit), encoding="utf-8")
        (out / "gate.md").write_text(render_markdown(res, git_commit=commit), encoding="utf-8")
    except OSError as exc:
        raise _fail(f"cannot write to {out}: {exc.strerror}", 1, "gate") from None
    for line in verdict_lines(res):
        typer.echo(line)
    typer.echo(f"Report written to {out}")
