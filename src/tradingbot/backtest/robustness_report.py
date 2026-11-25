"""Self-contained HTML robustness report (stdlib only, deterministic, all text escaped)."""

import json
from collections.abc import Sequence
from decimal import Decimal
from html import escape

from tradingbot.backtest.metrics import Metrics
from tradingbot.backtest.report import CSS, money, num, pct
from tradingbot.backtest.robustness import (
    CrisisRow,
    RobustnessResult,
    SweepResult,
    WalkForwardResult,
)

_CAVEATS = (
    "Every strategy sub-run is one trader with share 1 in the multi-trader engine under the risk "
    "limits above, with its ledger recorded, reconciled and P&L-checked in memory. After a trip "
    "the run stays in cash. The benchmark has no limits.",
    "buy_and_hold decides once, on the first session: a symbol without a bar then is never bought, "
    "and an order the limits drop is not retried.",
    "Every window starts with fresh initial cash; positions are not carried between windows.",
    "Split and fold windows start on their first session with a benchmark bar, so strategy and "
    "benchmark share the start.",
    "The out-of-sample window is fixed before looking at results; do not move the split after.",
    "Grids are small on purpose; a wide grid mostly finds noise.",
    "Crisis periods outside the loaded data are shown as not covered, never truncated.",
    "Walk-forward folds are anchored to the start date, so windows run from the start day to the "
    "day before the same calendar date (for example 3 January to 2 January).",
    "The chained walk-forward return covers only the test years after the first train block, "
    "so it is not comparable with full-period numbers.",
    "Survivorship bias: free data lacks delisted stocks, so stock results are optimistic.",
)


def _years(n: int) -> str:
    return f"{n} year" if n == 1 else f"{n} years"


def _table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    h = "".join(f"<th>{escape(c)}</th>" for c in head)
    body = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{body}</table>"


def _params(p: object) -> str:
    return json.dumps(p, sort_keys=True, default=str)


def _trio(m: Metrics) -> list[str]:
    return [pct(m.cagr), pct(m.max_drawdown), num(m.sharpe)]


def _rng(r: tuple[Decimal | None, Decimal | None]) -> str:
    return f"{pct(r[0])} to {pct(r[1])}"


def _split_section(res: RobustnessResult) -> str:
    sp = res.split
    head = ["Series", "IS CAGR", "IS max DD", "IS Sharpe", "OOS CAGR", "OOS max DD", "OOS Sharpe"]
    rows = [[r.label, *_trio(r.in_sample), *_trio(r.out_sample)] for r in sp.rows]
    note = (
        f"In-sample {sp.in_sample[0]} to {sp.in_sample[1]}; "
        f"out-of-sample {sp.out_sample[0]} to {sp.out_sample[1]} (split {sp.split})."
    )
    return f"<p>{escape(note)}</p>{_table(head, rows)}"


def _sweep_section(sweeps: Sequence[SweepResult]) -> str:
    head = ["Params", "IS CAGR", "IS max DD", "IS Sharpe", "OOS CAGR", "OOS max DD", "OOS Sharpe"]
    parts = [
        "<p>Each point is run on the in-sample window; out-of-sample is shown, not chosen on.</p>"
    ]
    for s in sweeps:
        parts.append(f"<h3>{escape(s.strategy)}</h3>")
        if s.note:
            parts.append(f"<p>{escape(s.note)}</p>")
            continue
        rows = [[_params(p.params), *_trio(p.in_sample), *_trio(p.out_sample)] for p in s.points]
        parts.append(_table(head, rows))
        sharpe = f"{num(s.sharpe_range[0])} to {num(s.sharpe_range[1])}"
        parts.append(
            f"<p>Stability (in-sample, across the grid): CAGR {escape(_rng(s.cagr_range))}; "
            f"Sharpe {escape(sharpe)}.</p>"
        )
    return "".join(parts)


def _wf_section(results: Sequence[WalkForwardResult], res: RobustnessResult) -> str:
    head = [
        "Train (anchored to start date)",
        "Test",
        "Chosen",
        "Test CAGR",
        "Test return",
        "Test max DD",
        "Test Sharpe",
        "Bench return",
        "Bench max DD",
        "Bench Sharpe",
    ]
    parts = [
        f"<p>Train {_years(res.train_years)}, test {_years(res.test_years)}, step = test length. "
        "The grid point with the highest train-window Sharpe is run on the test window. "
        "Positions are reset each fold, so buy-in costs are paid every fold.</p>"
    ]
    for w in results:
        parts.append(f"<h3>{escape(w.strategy)}</h3>")
        if not w.folds:
            parts.append("<p>No folds (no grid or not enough history).</p>")
            continue
        rows = [
            [
                f"{f.fold.train[0]} to {f.fold.train[1]}",
                f"{f.fold.test[0]} to {f.fold.test[1]}",
                _params(f.chosen),
                pct(f.test.cagr),
                pct(f.test.total_return),
                pct(f.test.max_drawdown),
                num(f.test.sharpe),
                pct(f.benchmark.total_return),
                pct(f.benchmark.max_drawdown),
                num(f.benchmark.sharpe),
            ]
            for f in w.folds
        ]
        parts.append(_table(head, rows))
        parts.append(
            f"<p>Chained out-of-sample return: strategy {pct(w.chained_return)}, "
            f"benchmark {pct(w.chained_benchmark)}.</p>"
        )
    return "".join(parts)


def _crisis_section(rows: Sequence[CrisisRow]) -> str:
    parts = ["<p>Base value is the last session before the period, so the first day counts.</p>"]
    for r in rows:
        parts.append(f"<h3>{escape(r.name)} ({r.start} to {r.end})</h3>")
        if not r.covered:
            extra = (
                f" Covered range: {r.covered_range[0]} to {r.covered_range[1]}."
                if r.covered_range
                else ""
            )
            parts.append(f"<p>Not covered by the backtest sessions.{escape(extra)}</p>")
            continue
        rows_ = [[label, pct(ret), pct(dd)] for label, ret, dd in r.stats]
        parts.append(_table(["Series", "Total return", "Max drawdown"], rows_))
    return "".join(parts)


def render_robustness_report(res: RobustnessResult, *, cost_file: str, risk_file: str) -> str:
    sp = res.split
    grids = {k: [dict(p) for p in v] for k, v in res.grids.items()}
    header = [
        ("Period", f"{res.start} to {res.end}"),
        (
            "Split",
            f"{sp.split} (IS {sp.in_sample[0]} to {sp.in_sample[1]}, "
            f"OOS {sp.out_sample[0]} to {sp.out_sample[1]})",
        ),
        ("Initial cash", f"{money(res.cash)} SEK"),
        ("Cost config", cost_file),
        ("Symbols", ", ".join(res.symbols)),
        ("Risk limits", f"{risk_file}, enforced: {json.dumps(res.risk.model_dump(mode='json'))}"),
        ("Data snapshot", res.data_snapshot),
        ("Walk-forward", f"train {_years(res.train_years)}, test {_years(res.test_years)}"),
        ("Grids", json.dumps(grids, sort_keys=True, default=str)),
    ]
    head = "".join(f"<tr><th>{escape(k)}</th><td>{escape(v)}</td></tr>" for k, v in header)
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8"><title>Robustness report</title>',
        f"<style>{CSS}</style></head><body>",
        "<h1>Robustness report</h1>",
        f"<table>{head}</table>",
        "<h2>Out-of-sample split</h2>",
        _split_section(res),
        "<h2>Parameter sweep</h2>",
        _sweep_section(res.sweeps),
        "<h2>Walk-forward</h2>",
        _wf_section(res.walk_forward, res),
        "<h2>Crisis periods</h2>",
        _crisis_section(res.crisis),
        "<h2>Drawdown trips (rules 3 and 4)</h2>",
        "<ul>" + "".join(f"<li>{escape(t)}</li>" for t in res.trips or ("None.",)) + "</ul>",
        "<h2>Rolled windows</h2>",
        "<ul>"
        + "".join(f"<li>{r.window}: {r.planned} to {r.start}</li>" for r in res.rolls)
        + ("" if res.rolls else "<li>None.</li>")
        + "</ul>",
        "<h2>Assumptions and caveats</h2>",
        "<ul>" + "".join(f"<li>{escape(c)}</li>" for c in _CAVEATS) + "</ul>",
        "</body></html>",
    ]
    return "\n".join(parts) + "\n"
