"""Self-contained HTML report of a multi-trader backtest (deterministic, all text escaped)."""

import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from html import escape
from itertools import cycle

from tradingbot.backtest.metrics import Metrics
from tradingbot.backtest.multi_run import MultiBacktest, RunOutput
from tradingbot.backtest.report import (
    BENCH_COLOR,
    COLORS,
    CSS,
    METRIC_ROWS,
    chart,
    drawdown_curve,
    money,
    num,
    pct,
)

_SYSTEM = "system"
_Column = tuple[str, Metrics | None]

_ASSUMPTIONS = (
    "No withholding tax is modelled (ISK, accumulating EU ETFs).",
    "No external cash flows; each trader has a constant share of the initial capital.",
    "The benchmark is buy and hold of the benchmark instrument with the same costs.",
    "Survivorship bias: free data lacks delisted stocks, so stock results are optimistic.",
    "The system row includes idle unallocated cash; the benchmark uses the total initial cash, "
    "over the same window and with the same costs.",
    "The monitor run (both drawdown limits 1) is a diagnostic; only the enforced run counts.",
    "Postings, reconciliation with the simulator and the P&L identity were checked in memory.",
)


def columns(run: RunOutput) -> list[_Column]:
    cols: list[_Column] = [(f"trader {t}", r.metrics) for t, r in run.report.traders.items()]
    return [*cols, (_SYSTEM, run.report.system)]


def echo_lines(bt: MultiBacktest) -> list[str]:
    """CAGR, max drawdown and Sharpe per row for both runs, plus the benchmark."""
    out = []
    for name, run in (("enforced", bt.enforced), ("monitor", bt.monitor)):
        for label, m in (*columns(run), (bt.benchmark.label, bt.benchmark.metrics)):
            out.append(f"{name} {label}: {_summary(m)}")
    return out


def _summary(m: Metrics | None) -> str:
    if m is None:
        return "n/a"
    return f"CAGR {pct(m.cagr)}, max DD {pct(m.max_drawdown)}, Sharpe {num(m.sharpe)}"


def render_multi_report(bt: MultiBacktest, *, run_id: str, files: Mapping[str, str]) -> str:
    enforced = bt.enforced
    cols = [*columns(enforced), (bt.benchmark.label, bt.benchmark.metrics)]
    # keyed by display label, which carries the kind: a trader can never collide with "system"
    curves = {
        f"trader {t}": [(p.session, p.total_value_sek) for p in pts]
        for t, pts in enforced.result.trader_equity.items()
        if enforced.report.traders[t].metrics is not None
    }
    curves[_SYSTEM] = [(p.session, p.total_value_sek) for p in enforced.result.equity_curve]
    curves[bt.benchmark.label] = [
        (p.session, p.total_value_sek) for p in bt.benchmark.result.equity_curve
    ]
    curves = {k: c for k, c in curves.items() if c}
    colors = dict(zip(curves, cycle(COLORS), strict=False))
    colors[bt.benchmark.label] = BENCH_COLOR
    drawdowns = {k: drawdown_curve(c, c[0][1]) for k, c in curves.items()}
    legend = " ".join(
        f'<span class="sw" style="background:{colors[k]}"></span> {escape(k)}' for k in curves
    )
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8"><title>Multi-trader backtest</title>',
        f"<style>{CSS}</style></head><body>",
        "<h1>Multi-trader backtest report</h1>",
        _header(bt, run_id, files),
        "<h2>Traders</h2>",
        _traders(bt),
        "<h2>Metrics (enforced limits, the headline)</h2>",
        _metrics(cols),
        "<h2>Equity (SEK)</h2>",
        f"<p>{legend}</p>",
        chart(curves, colors, "Equity curves in SEK", money),
        "<h2>Drawdown</h2>",
        chart(drawdowns, colors, "Drawdown from running peak", pct),
        "<h2>Trips, funding and orders (enforced)</h2>",
        _details(enforced),
        "<h2>Risk decisions (enforced)</h2>",
        _decisions(enforced),
        "<h2>Diagnostic: monitor run (both drawdown limits 1, not for the gate)</h2>",
        _metrics([*columns(bt.monitor), (bt.benchmark.label, bt.benchmark.metrics)]),
        _details(bt.monitor),
        _decisions(bt.monitor),
        # "Passed" is safe to state: run_multi raises before a report exists if any check fails
        "<h2>Reconciliation</h2>",
        "<p>Passed for both runs: ledger postings folded to the simulator's positions and cash "
        "each session, and the P&amp;L identity explains every NAV.</p>",
        "<h2>Assumptions</h2>",
        "<ul>" + "".join(f"<li>{escape(a)}</li>" for a in _ASSUMPTIONS) + "</ul>",
        "</body></html>",
    ]
    return "\n".join(parts) + "\n"


def _table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    h = "".join(f"<th>{escape(c)}</th>" for c in head)
    body = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{body}</table>"


def _header(bt: MultiBacktest, run_id: str, files: Mapping[str, str]) -> str:
    risk = bt.enforced.risk.model_dump()
    limits = json.dumps(risk, sort_keys=True, default=str)
    monitor = json.dumps(bt.monitor.risk.model_dump(), sort_keys=True, default=str)
    rows = [
        ("Run id", f"{run_id} (the monitor run uses it in memory only, never stored)"),
        ("Period", f"{bt.start} to {bt.end}"),
        ("Initial cash", f"{money(bt.cash)} SEK"),
        *((f"{k} file", v) for k, v in files.items()),
        ("Benchmark", _benchmark(bt)),
        ("Data snapshot", bt.data_snapshot),
        ("Limits (enforced)", limits),
        ("Limits (monitor)", monitor),
    ]
    body = "".join(f"<tr><th>{escape(k)}</th><td>{escape(v)}</td></tr>" for k, v in rows)
    return f"<table>{body}</table>"


def _benchmark(bt: MultiBacktest) -> str:
    b = bt.benchmark
    params = json.dumps(dict(b.params), sort_keys=True, default=str)
    return f"{', '.join(b.symbols)}, schedule {b.schedule.value}, params {params}"


def _traders(bt: MultiBacktest) -> str:
    equity = bt.enforced.result.trader_equity
    rows = [
        [
            c.id,
            c.strategy,
            json.dumps(c.params, sort_keys=True, default=str),
            ", ".join(c.universe),
            c.schedule,
            pct(share),
            money(equity[c.id][0].total_value_sek),
        ]
        for c, share in bt.traders
    ]
    free = 1 - sum((share for _, share in bt.traders), Decimal(0))
    rows.append(
        ["unallocated", "", "", "", "", pct(free), money(bt.enforced.result.unallocated_sek)]
    )
    return _table(
        ["Trader", "Strategy", "Params", "Universe", "Schedule", "Share", "Start (SEK)"], rows
    )


def _metrics(cols: Sequence[_Column]) -> str:
    rows = [[label, *(fmt(m) if m else "n/a" for _, m in cols)] for label, fmt in METRIC_ROWS]
    return _table(["", *(name for name, _ in cols)], rows)


def _details(run: RunOutput) -> str:
    rows = []
    for t, r in run.report.traders.items():
        f = r.funding
        rows.append(
            [
                t,
                str(r.disabled_on or "no"),
                money(f.requested),
                money(f.funded),
                "n/a" if r.shortfall_share is None else pct(r.shortfall_share),
                str(r.reduced_buys),
                str(r.skipped_buys),
                str(r.dropped_after_split_sells),
            ]
        )
    rows.append([_SYSTEM, str(run.report.system_tripped_on or "no"), "", "", "", "", "", ""])
    head = ["Trader", "Tripped on", "Buys requested", "Buys funded", "Funding shortfall",
            "Reduced buys", "Skipped buys", "Sells dropped after split"]  # fmt: skip
    return _table(head, rows)


def _decisions(run: RunOutput) -> str:
    counts = sorted(
        (f"{d.value} {d.name}", a.value, n) for (d, a), n in run.report.risk_decisions.items()
    )
    if not counts:
        return "<p>No risk decisions.</p>"
    return _table(["Rule", "Action", "Count"], [[r, a, str(n)] for r, a, n in counts])
