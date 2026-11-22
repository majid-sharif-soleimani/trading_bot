"""Data-quality checks and Markdown report, computed from the database only.

The `check_*` functions are pure (bars and trading days in, findings out) so they can be
tested without a database. `build_report` loads stored data and applies them.
"""

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from tradingbot.data.calendars import CalendarError, previous_trading_day, trading_days
from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.domain.market import Bar

DEFAULT_REPORT_PATH = Path("reports/data-quality.md")
DEFAULT_JUMP_THRESHOLD = Decimal("0.25")
MAX_FX_GAP_DAYS = 7


@dataclass(frozen=True)
class Finding:
    subject: str  # instrument symbol or FX pair
    kind: str
    day: date | None
    detail: str


@dataclass(frozen=True)
class Coverage:
    subject: str
    first: date | None
    last: date | None
    count: int


@dataclass
class QualityReport:
    generated: date
    coverage: list[Coverage] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


def check_gaps(subject: str, bars: Sequence[Bar], sessions: Sequence[date]) -> list[Finding]:
    """Trading days between the first and last bar with no bar."""
    if not bars:
        return []
    have = {b.day for b in bars}
    first, last = min(have), max(have)
    return [
        Finding(subject, "gap", d, "no bar on trading day")
        for d in sessions
        if first <= d <= last and d not in have
    ]


def check_extra_bars(subject: str, bars: Sequence[Bar], sessions: Sequence[date]) -> list[Finding]:
    """Bars on days that are not trading days (`sessions` must span the bars).

    A bar with volume means the market likely traded, so the calendar may be wrong
    (`calendar_disagreement`); a zero-volume bar is vendor filler (`extra_bar`), which
    the sync normally drops before storing.
    """
    valid = set(sessions)
    return [
        Finding(subject, "calendar_disagreement", b.day, f"volume {b.volume} on non-trading day")
        if b.volume > 0
        else Finding(subject, "extra_bar", b.day, "zero-volume bar on non-trading day")
        for b in bars
        if b.day not in valid
    ]


def check_jumps(
    subject: str, bars: Sequence[Bar], threshold: Decimal = DEFAULT_JUMP_THRESHOLD
) -> list[Finding]:
    """Flag adj_close jumps above `threshold`, and raw-close jumps adj_close does not follow.

    Adjusted prices already absorb splits and dividends, so a large adj_close move is a
    real price move (or bad data). A raw-close move that adj_close does not follow (the
    raw/adj ratio changes by more than `threshold`) suggests a split or other corporate
    action; verify it was adjusted correctly.
    """
    findings: list[Finding] = []
    ordered = sorted(bars, key=lambda b: b.day)
    for prev, cur in itertools.pairwise(ordered):
        adj = cur.adj_close / prev.adj_close
        raw = cur.close / prev.close
        if abs(adj - 1) > threshold:
            findings.append(
                Finding(subject, "adj_jump", cur.day, f"adj_close moved {(adj - 1):+.1%}")
            )
        if abs(raw / adj - 1) > threshold:
            findings.append(
                Finding(
                    subject,
                    "raw_jump_unmatched",
                    cur.day,
                    f"close moved {(raw - 1):+.1%} but adj_close moved {(adj - 1):+.1%}"
                    " (informational: may be a genuine split)",
                )
            )
    return findings


def check_stale(subject: str, last_bar: date | None, expected: date) -> list[Finding]:
    """The last bar should be no older than `expected` (previous trading day before today)."""
    if last_bar is not None and last_bar < expected:
        return [Finding(subject, "stale", last_bar, f"last bar older than {expected}")]
    return []


def check_fx_gaps(
    subject: str, days: Sequence[date], max_gap: int = MAX_FX_GAP_DAYS
) -> list[Finding]:
    ordered = sorted(set(days))
    return [
        Finding(subject, "fx_gap", cur, f"{(cur - prev).days} days since {prev}")
        for prev, cur in itertools.pairwise(ordered)
        if (cur - prev).days > max_gap
    ]


def _load_bars(
    session: Session, symbol: str, instrument_id: int
) -> tuple[list[Bar], list[Finding]]:
    bars: list[Bar] = []
    findings: list[Finding] = []
    for r in session.scalars(
        select(PriceRow).where(PriceRow.instrument_id == instrument_id).order_by(PriceRow.date)
    ):
        try:
            bars.append(Bar(r.date, r.open, r.high, r.low, r.close, r.adj_close, r.volume))
        except ValueError as exc:  # e.g. zero or negative price; DB constraints should prevent it
            findings.append(Finding(symbol, "invalid_bar", r.date, str(exc)))
    return bars, findings


def build_report(
    session: Session, today: date, threshold: Decimal = DEFAULT_JUMP_THRESHOLD
) -> QualityReport:
    report = QualityReport(generated=today)
    for inst in session.scalars(select(InstrumentRow).order_by(InstrumentRow.symbol)):
        bars, findings = _load_bars(session, inst.symbol, inst.id)
        report.findings.extend(findings)
        days = [b.day for b in bars]
        report.coverage.append(
            Coverage(inst.symbol, min(days, default=None), max(days, default=None), len(bars))
        )
        if not bars:
            report.findings.append(Finding(inst.symbol, "no_data", None, "no stored bars"))
            continue
        try:
            sessions = trading_days(inst.exchange, min(days), max(days))
            expected = previous_trading_day(inst.exchange, today)
        except CalendarError as exc:
            report.findings.append(Finding(inst.symbol, "calendar", None, str(exc)))
        else:
            report.findings += check_gaps(inst.symbol, bars, sessions)
            report.findings += check_extra_bars(inst.symbol, bars, sessions)
            report.findings += check_stale(inst.symbol, max(days), expected)
        report.findings += check_jumps(inst.symbol, bars, threshold)
    pairs = session.execute(
        select(FxRateRow.base, FxRateRow.quote).distinct().order_by(FxRateRow.base, FxRateRow.quote)
    ).all()
    for base, quote in pairs:
        subject = f"{base}/{quote}"
        fx_days = list(
            session.scalars(
                select(FxRateRow.date)
                .where(FxRateRow.base == base, FxRateRow.quote == quote)
                .order_by(FxRateRow.date)
            )
        )
        report.coverage.append(Coverage(subject, fx_days[0], fx_days[-1], len(fx_days)))
        report.findings += check_fx_gaps(subject, fx_days)
    return report


def render_markdown(report: QualityReport) -> str:
    lines = [
        "# Data quality report",
        "",
        f"Generated: {report.generated.isoformat()}",
        "",
        "## Coverage",
        "",
        "| Subject | First | Last | Rows |",
        "|---|---|---|---|",
    ]
    for c in report.coverage:
        lines.append(f"| {c.subject} | {c.first or '-'} | {c.last or '-'} | {c.count} |")
    lines += ["", f"## Findings ({len(report.findings)})", ""]
    if not report.findings:
        lines.append("None.")
    for f in report.findings:
        when = f" {f.day.isoformat()}" if f.day else ""
        lines.append(f"- {f.subject}: {f.kind}{when} - {f.detail}")
    return "\n".join(lines) + "\n"


def write_report(report: QualityReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(report), encoding="utf-8")


def console_summary(report: QualityReport) -> str:
    kinds: dict[str, int] = {}
    for f in report.findings:
        kinds[f.kind] = kinds.get(f.kind, 0) + 1
    detail = ", ".join(f"{k}={n}" for k, n in sorted(kinds.items()))
    return f"Data quality: {len(report.coverage)} series, {len(report.findings)} findings" + (
        f" ({detail})" if detail else ""
    )
