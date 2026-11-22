"""Self-contained HTML backtest report (stdlib only, deterministic, all text escaped).

Decimals are turned into display strings only here, at the edge: no float is used, and
chart coordinates are computed in Decimal. No database, clock or network.
"""

import json
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from html import escape
from itertools import cycle

from tradingbot.backtest.metrics import Metrics
from tradingbot.backtest.run import BacktestRun, SeriesRun

_COLORS = ("#1f77b4", "#2ca02c", "#9467bd", "#8c564b", "#17becf", "#e377c2")
_BENCH_COLOR = "#d62728"
_W, _H, _PAD = Decimal(900), Decimal(300), Decimal(10)
_NA = "n/a"

_ASSUMPTIONS = (
    "No withholding tax is modelled (ISK, accumulating EU ETFs).",
    "No external cash flows: no deposits or withdrawals during the run.",
    "The benchmark is buy and hold of the benchmark instrument and includes the same costs.",
    "Survivorship bias: free data lacks delisted stocks, so stock results are optimistic.",
)

_CSS = (
    "body{font-family:sans-serif;margin:2em;max-width:1000px}"
    "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:2px 8px;text-align:right}"
    "th:first-child,td:first-child{text-align:left}.sw{display:inline-block;width:1em;height:1em}"
)


def _pct(x: Decimal | None) -> str:
    return _NA if x is None else f"{x * 100:.2f}%"


def _num(x: Decimal | None) -> str:
    return _NA if x is None else f"{x:.2f}"


def _money(x: Decimal | None) -> str:
    return _NA if x is None else f"{x:,.2f}"


def _drawdown(m: Metrics) -> str:
    if m.drawdown_peak_date is None:
        return _NA
    return f"{_pct(m.max_drawdown)} ({m.drawdown_peak_date} to {m.drawdown_trough_date})"


def _recovery(m: Metrics) -> str:
    if m.drawdown_peak_date is None:
        return _NA
    if not m.recovered:
        return "not recovered"
    return f"{m.recovery_calendar_days} days ({m.recovery_sessions} sessions)"


_ROWS: tuple[tuple[str, Callable[[Metrics], str]], ...] = (
    ("End value (SEK)", lambda m: _money(m.end_value)),
    ("Total return", lambda m: _pct(m.total_return)),
    ("CAGR", lambda m: _pct(m.cagr)),
    ("Max drawdown (peak to trough)", _drawdown),
    ("Recovery after max drawdown", _recovery),
    ("Longest drawdown (sessions)", lambda m: str(m.longest_drawdown_sessions)),
    ("Sharpe", lambda m: _num(m.sharpe)),
    ("Sortino", lambda m: _num(m.sortino)),
    ("Calmar", lambda m: _num(m.calmar)),
    ("Profit factor", lambda m: _num(m.profit_factor)),
    ("Trades", lambda m: str(m.n_trades)),
    ("Turnover (per year)", lambda m: _pct(m.turnover)),
    ("Commission (SEK)", lambda m: _money(m.commission_sek)),
    ("Slippage (SEK)", lambda m: _money(m.slippage_sek)),
    ("FX fee (SEK)", lambda m: _money(m.fx_fee_sek)),
    ("Total costs (SEK)", lambda m: _money(m.total_costs_sek)),
    ("Cost share of gross profit", lambda m: _pct(m.cost_share)),
)


def render_report(run: BacktestRun, *, cost_file: str) -> str:
    series = [*run.strategies, run.benchmark]
    colors = {s.label: c for s, c in zip(run.strategies, cycle(_COLORS), strict=False)}
    colors[run.benchmark.label] = _BENCH_COLOR
    curves = {
        s.label: [(p.session, p.total_value_sek) for p in s.result.equity_curve] for s in series
    }
    drawdowns = {label: _drawdown_curve(c, run.cash) for label, c in curves.items()}
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8"><title>Backtest report</title>',
        f"<style>{_CSS}</style></head><body>",
        "<h1>Backtest report</h1>",
        _header(run, cost_file),
        "<h2>Metrics</h2>",
        _metrics_table(series),
        "<h2>Equity (SEK)</h2>",
        _legend(series, colors),
        _chart(curves, colors, "Equity curves in SEK", _money),
        "<h2>Drawdown</h2>",
        _chart(drawdowns, colors, "Drawdown from running peak", _pct),
        "<h2>Order notes by reason</h2>",
        _notes_table(series),
        "<h2>Assumptions</h2>",
        "<ul>" + "".join(f"<li>{escape(a)}</li>" for a in _ASSUMPTIONS) + "</ul>",
        "</body></html>",
    ]
    return "\n".join(parts) + "\n"


def _header(run: BacktestRun, cost_file: str) -> str:
    rows = [
        ("Period", f"{run.start} to {run.end}"),
        ("Initial cash", f"{_money(run.cash)} SEK"),
        ("Cost config", cost_file),
        ("Data snapshot", run.data_snapshot),
    ]
    for s in (*run.strategies, run.benchmark):
        params = json.dumps(dict(s.params), sort_keys=True, default=str)
        rows.append(
            (
                s.label,
                f"schedule {s.schedule.value}; params {params}; symbols {', '.join(s.symbols)}",
            )
        )
    body = "".join(f"<tr><th>{escape(k)}</th><td>{escape(v)}</td></tr>" for k, v in rows)
    return f"<table>{body}</table>"


def _metrics_table(series: Sequence[SeriesRun]) -> str:
    head = "".join(f"<th>{escape(s.label)}</th>" for s in series)
    lines = [f"<tr><th></th>{head}</tr>"]
    for label, fmt in _ROWS:
        cells = "".join(f"<td>{escape(fmt(s.metrics))}</td>" for s in series)
        lines.append(f"<tr><td>{escape(label)}</td>{cells}</tr>")
    return "<table>" + "".join(lines) + "</table>"


def _notes_table(series: Sequence[SeriesRun]) -> str:
    counts = {s.label: Counter(n.reason.value for n in s.result.order_notes) for s in series}
    reasons = sorted(set().union(*counts.values()))
    if not reasons:
        return "<p>No order notes.</p>"
    head = "".join(f"<th>{escape(s.label)}</th>" for s in series)
    lines = [f"<tr><th>Reason</th>{head}</tr>"]
    for r in reasons:
        cells = "".join(f"<td>{counts[s.label][r]}</td>" for s in series)
        lines.append(f"<tr><td>{escape(r)}</td>{cells}</tr>")
    return "<table>" + "".join(lines) + "</table>"


def _legend(series: Sequence[SeriesRun], colors: dict[str, str]) -> str:
    items = " ".join(
        f'<span class="sw" style="background:{colors[s.label]}"></span> {escape(s.label)}'
        for s in series
    )
    return f"<p>{items}</p>"


def _drawdown_curve(
    curve: Sequence[tuple[date, Decimal]], initial: Decimal
) -> list[tuple[date, Decimal]]:
    peak = initial
    out = []
    for d, v in curve:
        peak = max(peak, v)
        out.append((d, v / peak - 1))
    return out


def _chart(
    curves: dict[str, list[tuple[date, Decimal]]],
    colors: dict[str, str],
    title: str,
    fmt: Callable[[Decimal], str],
) -> str:
    points = [p for c in curves.values() for p in c]
    x0 = min(d.toordinal() for d, _ in points)
    x1 = max(d.toordinal() for d, _ in points)
    y0 = min(v for _, v in points)
    y1 = max(v for _, v in points)
    dx = Decimal(max(x1 - x0, 1))
    dy = (y1 - y0) or Decimal(1)
    span_x, span_y = _W - 2 * _PAD, _H - 2 * _PAD
    lines = []
    for label, curve in curves.items():
        coords = " ".join(
            f"{_PAD + span_x * (d.toordinal() - x0) / dx:.1f},"
            f"{_H - _PAD - span_y * (v - y0) / dy:.1f}"
            for d, v in curve
        )
        lines.append(
            f'<polyline fill="none" stroke="{colors[label]}" stroke-width="1.2" points="{coords}">'
            f"<title>{escape(label)}</title></polyline>"
        )
    axis = (
        f'<text x="{_PAD}" y="12" font-size="11">{escape(title)}: '
        f"{escape(fmt(y1))} (top), {escape(fmt(y0))} (bottom)</text>"
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_W}" height="{_H}" '
        f'viewBox="0 0 {_W} {_H}" role="img" aria-label="{escape(title)}">'
        f'<rect width="{_W}" height="{_H}" fill="#fff" stroke="#ccc"/>{axis}{"".join(lines)}</svg>'
    )
