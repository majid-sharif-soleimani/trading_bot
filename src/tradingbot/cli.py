"""Command-line entry point: wiring only (settings, engine, sources, clock)."""

import logging
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy.orm import Session, sessionmaker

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
