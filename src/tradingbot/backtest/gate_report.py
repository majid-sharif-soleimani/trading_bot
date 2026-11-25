"""Gate result as JSON (exact values) and Markdown (rounded for display only). Deterministic."""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import fields, is_dataclass
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from tradingbot.backtest.gate import Criterion, Judgement, Verdict, status
from tradingbot.backtest.gate_run import GateResult, Job, RunRecord

# The wording of the protocol, pinned by a test.
ALREADY_SEEN = (
    "Default-parameter runs over 2011-01-03..2026-11-20 on all non-benchmark instruments including "
    "stocks: trend CAGR 5.72% / max DD 18.02% / Sharpe 0.61; momentum 5.77% / 47.33% / 0.36; buy "
    "and hold 9.24% / 24.83% / 0.75; benchmark EUNL 13.13% / 29.95% / 0.87. Multi-trader 50/50 "
    "smoke run with limits: system 3.47% / 13.93% / 0.52. Phase 2 robustness reports also used "
    "this history. The out-of-sample window below is therefore pseudo out-of-sample; paper trading "
    "is the only true holdout."
)
NOTES = (
    ALREADY_SEEN,
    "2008 is not covered by the window. Crisis periods are not part of the criteria and are not "
    "covered by this report (`tradingbot robustness` has the crisis breakdown).",
    "Cash levels are neutral levels, not the real budget. Other levels never rescue a fail; a pass "
    "applies only at passing levels contiguous with the headline.",
    "IBKR fees are unconfirmed, so any pass is provisional.",
    "The pair and the diagnostics are reported only and cannot pass. They have no grid, "
    "walk-forward or stress runs, so criteria 4 to 6 are not run for them.",
    "Criterion 6 ignores trips and criterion 7 covers only base params at base costs. Trips in "
    "other enforced runs are listed and flagged without changing a verdict.",
    "Every run's ledger was recorded, reconciled and P&L-checked in memory; a failed check aborts "
    "the gate without a report. Nothing was written to the database.",
    "The JSON holds exact values; the tables are rounded for display only.",
)


def render_json(res: GateResult, *, git_commit: str) -> str:
    doc = {
        "protocol": "docs/design/gate-protocol.md",
        "notes": NOTES,
        "inputs": {
            "data_snapshot": res.snapshot.label,
            "last_bars": res.snapshot.last_bars,
            "git_commit": git_commit,
            "benchmark": res.benchmark,
            "instruments": res.symbols,
            "spec": res.spec,
            "configs": res.configs,
        },
        "windows": res.windows,
        "folds": res.folds,
        "rolls": res.rolls,
        "verdicts": [_verdict(v) for v in res.verdicts],
        "walk_forward": res.walk_forward,
        "runs": [{"label": j.label, "job": j, "result": r} for j, r in res.runs.items()],
    }
    return json.dumps(_plain(doc), indent=1) + "\n"


def _verdict(v: Verdict) -> dict[str, Any]:
    return {
        "name": v.name,
        "eligible": v.eligible,
        "passed": v.passed,
        "levels": [
            {
                "cash": x.cash,
                "passed": x.passed,
                "flags": x.flags,
                "other_trips": x.other_trips,
                "enforced": _judgement(x.enforced),
                "monitor": _judgement(x.monitor),
            }
            for x in v.levels
        ],
    }


def _judgement(j: Judgement) -> dict[str, Any]:
    return {
        "met": j.met,
        "criteria": [
            {
                "number": c.number,
                "rule": c.rule,
                "status": c.status,
                "passed": c.passed,
                "checks": c.checks,
            }
            for c in j.criteria
        ],
    }


def _plain(x: Any) -> Any:
    """The fields of dataclasses and models, and mappings, as dicts; other values as text."""
    if isinstance(x, BaseModel):
        return x.model_dump(mode="json")
    if is_dataclass(x):
        return {f.name: _plain(getattr(x, f.name)) for f in fields(x)}
    if isinstance(x, Mapping):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_plain(v) for v in x]
    return x if x is None or isinstance(x, bool | int | str) else str(x)


def headline(v: Verdict) -> str:
    if not v.eligible:
        return "reported only, cannot pass"
    return status(v.passed)


def verdict_lines(res: GateResult) -> list[str]:
    lines = [f"Data snapshot: {res.snapshot.label}"]
    lines += [f"Window {w}: {a}..{b}" for w, (a, b) in res.windows.items()]
    lines += [f"Rolled: {r.window} from {r.planned} to {r.start}" for r in res.rolls]
    if not res.rolls:
        lines.append("Rolled windows: none")
    for v in res.verdicts:
        lines.append(f"{v.name}: {headline(v)}")
        for x in v.levels:
            parts = [status(x.passed)] if v.eligible else []
            lines.append(f"  {x.cash} SEK: {', '.join([*parts, _summary(x.enforced)])}")
            lines += [f"    for decision-maker: {f}" for f in x.flags]
    return lines


def _summary(j: Judgement) -> str:
    parts = []
    for what, state in (("failed", "FAIL"), ("not run", "not run")):
        if numbers := [str(c.number) for c in j.criteria if c.status == state]:
            parts.append(f"criteria {what}: {', '.join(numbers)}")
    return "; ".join(parts) or "all criteria met"


def _num(x: Decimal | None) -> str:
    return "n/a" if x is None else f"{x:.6f}"


def _table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = [head, ["---"] * len(head), *rows]
    return ["| " + " | ".join(r) + " |" for r in lines] + [""]


def _checks(criterion: Criterion) -> list[list[str]]:
    n = str(criterion.number)
    if not criterion.checks:
        return [[n, "", "", "", "", criterion.status, ""]]
    return [
        [n, c.what, _num(c.value), _num(c.benchmark), _num(c.limit), status(c.passed), c.note]
        for c in criterion.checks
    ]


def _run(job: Job, r: RunRecord) -> list[str]:
    m = r.metrics
    values = [m.cagr, m.max_drawdown, m.sharpe, r.shortfall]
    return [job.label, *map(_num, values), "; ".join(r.trips) or "none"]


def render_markdown(res: GateResult, *, git_commit: str) -> str:
    out = ["# Phase 3 gate run", "", f"Git commit: {git_commit}", ""]
    out += [*(f"- {n}" for n in NOTES), "", "```", *verdict_lines(res), "```", ""]
    for v in res.verdicts:
        out += [f"## {v.name}: {headline(v)}", ""]
        for x in v.levels:
            for limits, judged in (("enforced", x.enforced), ("monitor, diagnostic", x.monitor)):
                out += [f"### {v.name}, {x.cash} SEK, {limits}: {_summary(judged)}", ""]
                head = ["Criterion", "Check", "Value", "Benchmark", "Limit", "Result", "Note"]
                out += _table(head, [row for c in judged.criteria for row in _checks(c)])
    out += ["## Criteria", ""]
    out += [f"{c.number}. {c.rule}" for c in res.verdicts[0].levels[0].enforced.criteria]
    out += ["", "## Enforced trips outside criterion 7", ""]
    trips = [(run, t) for v in res.verdicts for x in v.levels for run, t in x.other_trips.items()]
    out += _table(["Run", "Trips"], [[run, "; ".join(t)] for run, t in trips] or [["none", ""]])
    out += ["## Walk-forward", ""]
    head = ["Run", "Train", "Test", "Chosen", "Test return", "Benchmark return"]
    for w in res.walk_forward:
        label = f"{w.name}, {w.cash} SEK, {w.limits}"
        rows = [
            [
                label,
                "..".join(map(str, f.fold.train)),
                "..".join(map(str, f.fold.test)),
                " ".join(f"{k}={x}" for k, x in f.chosen.items()),
                _num(f.test.total_return),
                _num(f.benchmark.total_return),
            ]
            for f in w.result.folds
        ]
        chained = [_num(w.annualised), _num(w.annualised_benchmark)]
        out += _table(head, [*rows, [label, "", "", "annualised chained", *chained]])
    out += ["## Full and OOS runs", ""]
    head = ["Run", "CAGR", "Max drawdown", "Sharpe", "Funding shortfall", "Trips"]
    out += _table(head, [_run(j, r) for j, r in res.runs.items() if j.window in res.windows])
    return "\n".join(out).rstrip("\n") + "\n"
