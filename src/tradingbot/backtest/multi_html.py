"""Self-contained HTML report of a multi-trader backtest (deterministic, all text escaped)."""

import json
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from html import escape
from itertools import cycle

from tradingbot.backtest.metrics import Metrics, flow_adjusted
from tradingbot.backtest.multi_report import TraderReport, funded_curve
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
from tradingbot.traders.config import TraderConfig

_SYSTEM = "system"
_Column = tuple[str, Metrics | None]

_ASSUMPTIONS = (
    "No withholding tax is modelled (ISK, accumulating EU ETFs).",
    "No external cash flows. A share change moves capital between traders through unallocated; "
    "trader metrics and drawdowns are flow-adjusted, equity curves are SEK values with transfers.",
    "A trader funded later has metrics from its first close with capital, so over another window "
    "than the benchmark. Below 100 SEK a flow-affected trader has a return of 0.",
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
    funded = {f"trader {t}": funded_curve(enforced.result, t) for t in enforced.report.traders}
    curves = {k: [(p.session, p.total_value_sek) for p in pts] for k, (pts, _) in funded.items()}
    curves[_SYSTEM] = [(p.session, p.total_value_sek) for p in enforced.result.equity_curve]
    curves[bt.benchmark.label] = [
        (p.session, p.total_value_sek) for p in bt.benchmark.result.equity_curve
    ]
    curves = {k: c for k, c in curves.items() if c}
    colors = dict(zip(curves, cycle(COLORS), strict=False))
    colors[bt.benchmark.label] = BENCH_COLOR
    flows = {k: f for k, (_, f) in funded.items()}
    drawdowns = {
        k: drawdown_curve(flow_adjusted(c, flows.get(k, {})), c[0][1]) for k, c in curves.items()
    }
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
            ", ".join([pct(share), *_changes(c, equity[c.id][0].session, bt.end)]),
            money(equity[c.id][0].total_value_sek),
        ]
        for c, share in bt.traders
    ]
    free = 1 - sum((share for _, share in bt.traders), Decimal(0))
    rows.append(
        ["unallocated", "", "", "", "", pct(free), money(bt.enforced.result.start_unallocated_sek)]
    )
    return _table(
        ["Trader", "Strategy", "Params", "Universe", "Schedule", "Share", "Start (SEK)"], rows
    )


def _changes(c: TraderConfig, first: date, end: date) -> list[str]:
    later = [a for a in c.allocations or () if first < a.from_ <= end]
    return [f"{pct(a.budget_share)} from {a.from_}" for a in later]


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
    return _table(head, rows) + _windows(run) + _transfers(run)


def _windows(run: RunOutput) -> str:
    """The sessions behind each trader's metrics, and whether the benchmark covers the same."""

    def versus(r: TraderReport) -> str:
        if not r.same_window:
            return "not comparable: other window"
        return "flow-affected, same window" if r.has_flows else "same window, no flows"

    rows = [
        [t, str(r.first_session or "never funded"), str(r.sessions), str(r.low_capital_sessions),
         versus(r) if r.sessions else "n/a"]
        for t, r in run.report.traders.items()
    ]  # fmt: skip
    head = ["Trader", "First session", "Sessions", "Sessions below 100 SEK", "Benchmark"]
    return _table(head, rows)


def _transfers(run: RunOutput) -> str:
    """Capital moved by share changes, and what is still due after the last close."""
    result, unpaid = run.result, run.report.unpaid_releasers
    rows = [[str(x.session), x.trader_id, money(x.amount)] for x in result.transfers]
    due = [
        [t, money(max(x, Decimal(0))), money(max(-x, Decimal(0)))] for t, x in result.dues.items()
    ]
    if not due:
        return ""
    return (
        "<p>Capital transfers from unallocated (negative: to unallocated)</p>"
        + _table(["Session", "Transfer of", "SEK"], rows)
        + _table(["Share changed", "Still owes (SEK)", "Still to receive (SEK)"], due)
        + f"<p>Releasing traders with something still due: {len(unpaid)}"
        + (f" ({escape(', '.join(unpaid))})</p>" if unpaid else "</p>")
    )


def _decisions(run: RunOutput) -> str:
    counts = sorted(
        (f"{d.value} {d.name}", a.value, n) for (d, a), n in run.report.risk_decisions.items()
    )
    if not counts:
        return "<p>No risk decisions.</p>"
    return _table(["Rule", "Action", "Count"], [[r, a, str(n)] for r, a, n in counts])
