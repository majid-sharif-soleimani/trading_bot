"""Gate runner end to end on synthetic data: jobs, windows, report and CLI."""

import json
import re
import subprocess
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from decimal import InvalidOperation, localcontext
from itertools import product
from pathlib import Path
from typing import Any

import pytest
import yaml
from engine_helpers import bar, cost_config
from multi_helpers import limits
from run_helpers import BENCH, START, synthetic_inputs
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.backtest import gate_run, multi_run
from tradingbot.backtest.costs import CostConfig, load_cost_config
from tradingbot.backtest.gate import Criterion, Evidence, judge
from tradingbot.backtest.gate_report import (
    ALREADY_SEEN,
    render_json,
    render_markdown,
    verdict_lines,
)
from tradingbot.backtest.gate_run import (
    Costs,
    GateResult,
    GateSpec,
    Job,
    Limits,
    ParamItems,
    PinnedSnapshot,
    RunRecord,
    load_gate_configs,
    load_snapshot,
    run_gate,
)
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.backtest.metrics import annualised
from tradingbot.backtest.multi_ledger import ReconciliationError
from tradingbot.backtest.multi_run import run_multi
from tradingbot.backtest.robustness import Roll
from tradingbot.backtest.run import run_benchmark
from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.data.universe import UniverseEntry
from tradingbot.risk import RiskConfig
from tradingbot.risk.config import load_risk_config

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = " ".join((ROOT / "docs/design/gate-protocol.md").read_text(encoding="utf-8").split())
SYMBOLS = ["AAA", "BBB", "BCH"]
END = date(2012, 3, 30)
SNAPSHOT = synthetic_inputs().data_snapshot
SPEC = GateSpec(
    start=START,
    end=END,
    cash_levels=(D(50000), D(100000)),
    headline=D(100000),
    train_years=1,
    test_years=1,
    grids={
        "trend": ({"window": 5}, {"window": 20}),
        "momentum": ({"lookback": 20, "top_n": 2}, {"lookback": 60, "top_n": 2}),
    },
)
ONE = replace(SPEC, cash_levels=(D(100000),))  # quicker
PINNED = PinnedSnapshot(label=SNAPSHOT, last_bars=dict.fromkeys(SYMBOLS, END))
PARAMS = {"trend": "{window: 20}", "momentum": "{lookback: 20, skip: 1, top_n: 2}"}


def trader(strategy: str, share: str = "1") -> str:
    return (
        f"  - {{id: {strategy}, strategy: {strategy}, params: {PARAMS[strategy]}, "
        f"universe: [AAA, BBB, BCH], schedule: monthly, budget_share: {share}, "
        "approval: manual, account: acct, enabled: true}\n"
    )


def make_gate_dir(tmp_path: Path) -> Path:
    d = tmp_path / "gate"
    d.mkdir()
    files = {
        "trend": trader("trend"),
        "momentum": trader("momentum"),
        "pair": trader("trend", "0.5") + trader("momentum", "0.5"),
    }
    for name, text in files.items():
        (d / f"{name}.yaml").write_text(f"traders:\n{text}", encoding="utf-8")
    last = ", ".join(f"{s}: {END}" for s in SYMBOLS)
    (d / "snapshot.yaml").write_text(
        f'snapshot: {{label: "{SNAPSHOT}", last_bars: {{{last}}}}}', encoding="utf-8"
    )
    stress = (ROOT / "config/gate/costs-stress.yaml").read_text(encoding="utf-8")
    (d / "costs-stress.yaml").write_text(stress, encoding="utf-8")
    return d


@pytest.fixture
def gate_dir(tmp_path: Path) -> Path:
    return make_gate_dir(tmp_path)


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory) -> GateResult:
    """The run without binding limits, shared by the tests that only read it."""
    return gate(make_gate_dir(tmp_path_factory.mktemp("plain")))


def gate(
    gate_dir: Path,
    risk: RiskConfig | None = None,
    inputs: BacktestInputs | None = None,
    costs: CostConfig | None = None,
    **kw: Any,
) -> GateResult:
    configs = load_gate_configs(gate_dir, SYMBOLS, costs or cost_config("5"), risk or limits())
    args: dict[str, Any] = {"snapshot": PINNED, "spec": SPEC} | kw
    return run_gate(inputs or synthetic_inputs(), "BCH", configs, **args)


def find(
    res: GateResult, name: str | None, window: str, cash: D, costs: str, limits: str | None
) -> RunRecord:
    """The run with the base params."""
    params = tuple(sorted(res.configs.traders[name][0].params.items())) if name else ()
    (record,) = [
        r
        for j, r in res.runs.items()
        if (j.name, j.window, j.cash, j.costs, j.limits) == (name, window, cash, costs, limits)
        and j.params in ((), params)
    ]
    return record


def expected_jobs(res: GateResult) -> set[Job]:
    """Every run of the protocol, spelled out here; the test folds follow the train Sharpes."""
    jobs: set[Job] = set()
    stems = {"trend": True, "momentum": True, "pair": False}
    sides: tuple[Limits, Limits] = ("enforced", "monitor")
    cost_names: tuple[Costs, Costs] = ("base", "stress")
    for (name, candidate), cash, side in product(stems.items(), SPEC.cash_levels, sides):
        base = res.configs.traders[name][0].params
        grid = [{**base, **p} for p in SPEC.grids[name]] if candidate else []
        for window, days in res.windows.items():
            for costs in cost_names:
                jobs.add(Job(None, (), window, *days, cash, costs, None))
                points = [base, *grid] if costs == "base" else [base]
                for p in points if candidate else ([{}] if costs == "base" else []):
                    items = tuple(sorted(p.items()))
                    jobs.add(Job(name, items, window, *days, cash, costs, side))
        for f in res.folds if candidate else ():
            (a, b), (c, d) = f.train, f.test
            window = f"fold train {a}..{b}"
            items_of = [tuple(sorted(p.items())) for p in grid]
            train = [Job(name, x, window, a, b, cash, "base", side) for x in items_of]
            sharpes = [res.runs[j].metrics.sharpe or D("-Infinity") for j in train]
            chosen = train[sharpes.index(max(sharpes))].params
            test = f"fold test {c}..{d}"
            jobs |= {*train, Job(name, chosen, test, c, d, cash, "base", side)}
            jobs.add(Job(None, (), test, c, d, cash, "base", None))
    return jobs


def test_spec_is_the_protocol() -> None:
    spec = GateSpec()
    assert f"**Window:** {spec.start}..{spec.end}" in PROTOCOL
    assert "headline 100,000 SEK; also 25k, 50k and 250k" in PROTOCOL
    assert spec.cash_levels == (D(25000), D(50000), D(100000), D(250000))
    assert spec.headline == 100000
    assert "trend 150/180/200/220/250; momentum lookback 63/126/189/252 x top_n 3/4" in PROTOCOL
    assert [p["window"] for p in spec.grids["trend"]] == [150, 180, 200, 220, 250]
    assert [tuple(p.values()) for p in spec.grids["momentum"]] == [
        (lb, n) for lb in (63, 126, 189, 252) for n in (3, 4)
    ]
    assert "(5 years / 1 year, same grids)" in PROTOCOL
    assert (spec.train_years, spec.test_years) == (5, 1)
    start = PROTOCOL.index("Default-parameter runs")
    assert PROTOCOL[start : PROTOCOL.index(" The report must print these numbers.")] == ALREADY_SEEN


def test_repository_configs_load_and_the_base_is_a_grid_point() -> None:
    etfs = ["EUNL", "XMEU", "XACT-SVERIGE", "IS3N", "XGLE"]
    costs = load_cost_config(ROOT / "config/costs.yaml")
    configs = load_gate_configs(ROOT / "config/gate", etfs, costs, limits())
    assert list(configs.traders)[:2] == ["trend", "momentum"] and len(configs.traders) == 6
    for name, grid in GateSpec().grids.items():
        (config,) = configs.traders[name]
        assert {**config.params} in [{**config.params, **p} for p in grid]
        assert config.schedule == "monthly"


def test_windows_jobs_and_verdicts(plain: GateResult) -> None:
    res = plain
    days = [d for d in synthetic_inputs().sessions if START <= d <= END]
    assert res.windows == {"full": (START, END), "OOS": (days[int(0.7 * len(days))], END)}
    assert [(v.name, v.eligible) for v in res.verdicts] == [
        ("trend", True), ("momentum", True), ("pair", False),
    ]  # fmt: skip
    assert len(res.walk_forward) == 2 * 2 * 2 and len(res.folds) == 1
    ours = [j for j in res.runs if j.name]
    assert set(res.runs) == expected_jobs(res)
    assert all(j.window in ("full", "OOS") for j in ours if j.costs == "stress")
    assert {r.metrics.start_value for j, r in res.runs.items() if j.cash == 50000} == {D(50000)}
    for j in ours:  # every window has its benchmark with the same start, cash and costs
        if "train" not in j.window:
            assert replace(j, name=None, params=(), limits=None) in res.runs


def test_runs_equal_the_multi_backtest_and_the_benchmark(gate_dir: Path) -> None:
    risk = limits(system_max_drawdown="0.02", max_symbol_capital_share="0.4")
    res = gate(gate_dir, risk, spec=ONE)
    for name in ("trend", "pair"):
        expected = run_multi(
            synthetic_inputs(), res.configs.traders[name], risk, benchmark_symbol="BCH",
            run_id="x", start=START, end=END, cash=D(100000), cost_config=cost_config("5"),
        )  # fmt: skip
        for side, out in (("enforced", expected.enforced), ("monitor", expected.monitor)):
            record = find(res, name, "full", D(100000), "base", side)
            assert record.metrics == out.report.system
            assert bool(record.trips) == (side == "enforced")
            shortfalls = [t.shortfall_share for t in out.report.traders.values()]
            known = [x for x in shortfalls if x is not None]
            assert record.shortfall == max(known, default=None)
            if name == "trend":  # at share 1 the trader's figures are the system's
                (t,) = out.report.traders.values()
                assert t.metrics is not None
                assert (t.metrics.cagr, t.metrics.sharpe, t.metrics.max_drawdown) == (
                    out.report.system.cagr, out.report.system.sharpe,
                    out.report.system.max_drawdown,
                )  # fmt: skip
    stress = load_cost_config(gate_dir / "costs-stress.yaml")
    oos = res.windows["OOS"]
    bench = run_benchmark(
        synthetic_inputs(), "BCH", start=oos[0], end=oos[1], cash=D(100000), cost_config=stress
    )
    assert find(res, None, "OOS", D(100000), "stress", None).metrics == bench.metrics


def test_verdict_uses_the_matching_runs(gate_dir: Path) -> None:
    res = gate(gate_dir, limits(system_max_drawdown="0.02"))
    for v, level in [(a, x) for a in res.verdicts if a.eligible for x in a.levels]:
        for judged, side in ((level.enforced, "enforced"), (level.monitor, "monitor")):

            def run(
                params: ParamItems, window: str, costs: Costs, bench: bool = False,
                name: str = v.name, cash: D = level.cash, limit: Any = side,
            ) -> RunRecord:  # fmt: skip
                start, end = res.windows[window]
                if bench:
                    return res.runs[Job(None, (), window, start, end, cash, costs, None)]
                return res.runs[Job(name, params, window, start, end, cash, costs, limit)]

            base: ParamItems = tuple(sorted(res.configs.traders[v.name][0].params.items()))

            def six(params: ParamItems, costs: Costs, run: Any = run) -> list[tuple[Any, ...]]:
                """(value, benchmark, limit, passed) of criteria 1-3, full then OOS."""
                out: list[tuple[Any, ...]] = []
                for field in ("cagr", "max_drawdown", "sharpe"):
                    for w in ("full", "OOS"):
                        x = getattr(run(params, w, costs).metrics, field)
                        y = getattr(run(params, w, costs, bench=True).metrics, field)
                        if x is None or y is None:
                            out.append((x, y, None, False))
                            continue
                        with localcontext(prec=200):
                            limit = {
                                "cagr": y - D("0.01"),
                                "max_drawdown": y * D("0.75") if w == "full" else y,
                                "sharpe": y,
                            }[field]
                        good = {
                            "cagr": x >= limit,
                            "max_drawdown": x <= limit if w == "full" else x < limit,
                            "sharpe": x > limit,
                        }[field]
                        out.append((x, y, limit, good))
                return out

            def shown(*criteria: Criterion) -> list[tuple[Any, ...]]:
                return [
                    (k.value, k.benchmark, k.limit, k.passed) for c in criteria for k in c.checks
                ]

            c = judged.criteria
            assert shown(*c[:3]) == six(base, "base")
            assert shown(c[5]) == six(base, "stress") and len(c[5].checks) == 6
            assert six(base, "stress") != six(base, "base")  # the two cost configs differ
            grid: list[ParamItems] = [
                tuple(sorted({**dict(base), **p}.items())) for p in SPEC.grids[v.name]
            ]
            good = sum(all(x[3] for x in six(p, "base")) for p in grid)
            assert (c[3].checks[0].value, c[3].checks[0].note) == (good, f"of {len(grid)}")
            assert c[3].checks[0].passed == (4 * good >= 3 * len(grid))
            cagrs = [run(p, "full", "base").metrics.cagr for p in grid]
            assert all(x is not None for x in cagrs)
            with localcontext(prec=200):
                spread = max(x for x in cagrs if x) - min(x for x in cagrs if x)
            assert c[3].checks[1].value == spread
            assert c[3].checks[1].passed == (spread <= D("0.03"))
            assert c[3].checks[2].passed
            for k, w in enumerate(("full", "OOS")):
                assert c[6].checks[k].value == len(run(base, w, "base").trips)
        assert not level.enforced.criteria[6].passed and level.monitor.criteria[6].passed
        assert any("monitor verdict differs" in f for f in level.flags)
    assert not any(v.passed for v in res.verdicts)


def test_other_trips_are_listed_and_flagged(gate_dir: Path) -> None:
    res = gate(gate_dir, limits(system_max_drawdown="0.02"), spec=ONE)
    for v in res.verdicts:
        base = tuple(sorted(res.configs.traders[v.name][0].params.items()))
        expected = {
            j.label: r.trips
            for j, r in res.runs.items()
            if j.name == v.name and j.limits == "enforced" and r.trips
            if v.eligible
            and not (j.window in ("full", "OOS") and j.params == base and j.costs == "base")
        }
        (level,) = v.levels
        assert level.other_trips == expected
        if not v.eligible:
            continue
        kinds = {(j.window.split()[1] if "fold" in j.window else j.costs) for j in res.runs
                 if j.label in expected}  # fmt: skip
        assert kinds == {"base", "stress", "train", "test"}
        (flag,) = [f for f in level.flags if "outside criterion 7" in f]
        assert f"in {len(expected)} runs: " in flag and all(x in flag for x in expected)
        assert flag in "\n".join(verdict_lines(res))
        doc = json.loads(render_json(res, git_commit="abc"))
        (entry,) = [x for x in doc["verdicts"] if x["name"] == v.name]
        shown = entry["levels"][0]
        assert flag in shown["flags"]
        assert shown["other_trips"] == {k: list(t) for k, t in expected.items()}
        md = render_markdown(res, git_commit="abc").split("## Enforced trips outside criterion 7")
        assert all(f"| {k} | {'; '.join(t)} |" in md[1] for k, t in expected.items())


def test_rule_3_trip_reaches_the_verdict(gate_dir: Path) -> None:
    risk = limits(trader_max_drawdown="0.02", system_max_drawdown="0.9")
    res = gate(gate_dir, risk, spec=ONE)
    trips = find(res, "trend", "full", D(100000), "base", "enforced").trips
    assert len(trips) == 1 and re.fullmatch(r"rule 3 trend \d{4}-\d\d-\d\d", trips[0])
    criterion = res.verdicts[0].levels[0].enforced.criteria[6]
    assert not criterion.passed
    assert (criterion.checks[0].value, criterion.checks[0].note) == (1, trips[0])
    pair = find(res, "pair", "full", D(100000), "base", "enforced").trips
    assert [t.split()[:3] for t in pair] == [["rule", "3", "momentum"], ["rule", "3", "trend"]]


def oos_only() -> BacktestInputs:
    """Prices fall until just before the OOS window, jump over the mean, then collapse.

    Trend decides monthly: in the full window it is never invested, while the fresh OOS run
    decides on its first session and buys before the collapse.
    """
    inputs = synthetic_inputs()
    days = list(inputs.sessions)
    k = int(D("0.7") * len(days))
    month = [d for d in days if d.strftime("%Y-%m") == days[k].strftime("%Y-%m")]
    assert month[0] < days[k - 1] and days[k + 4] in month  # the spike is within one month
    prices = [D(500) - D(i) / 2 for i in range(len(days))]
    for i in range(k - 1, k + 2):
        prices[i] = D(600)
    flat = {s: [bar(d, str(p)) for d, p in zip(days, prices, strict=True)] for s in SYMBOLS}
    return replace(inputs, bars=flat)


def test_trip_in_oos_only_fails_criterion_7(gate_dir: Path) -> None:
    # A slow drift afterwards, so the 20-day trend sees only the spike above its mean.
    res = gate(gate_dir, limits(trader_max_drawdown="0.1", system_max_drawdown="0.9"),
               inputs=oos_only(), spec=ONE)  # fmt: skip
    full, oos = (find(res, "trend", w, D(100000), "base", "enforced") for w in ("full", "OOS"))
    assert full.trips == () and len(oos.trips) == 1 and oos.trips[0].startswith("rule 3 trend")
    criterion = res.verdicts[0].levels[0].enforced.criteria[6]
    assert [c.passed for c in criterion.checks] == [True, False, True]
    assert not criterion.passed


def gappy() -> BacktestInputs:
    """Opens above the closes, so buys sized at the close are short of cash at the open."""
    inputs = synthetic_inputs()
    return replace(inputs, bars={
        s: [bar(b.day, str(b.close * D("1.04")), str(b.close)) for b in bars]
        for s, bars in inputs.bars.items()
    })  # fmt: skip


def captured(monkeypatch: pytest.MonkeyPatch) -> list[Evidence]:
    """All enforced evidence the runner hands to the verdict code."""
    seen: list[Evidence] = []
    real = gate_run.judge_levels

    def spy(name: str, enforced: Any, monitor: Any, **kw: Any) -> Any:
        seen.extend(enforced.values())
        return real(name, enforced, monitor, **kw)

    monkeypatch.setattr(gate_run, "judge_levels", spy)
    return seen


def test_shortfalls_reach_the_evidence_the_console_and_the_json(
    gate_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = captured(monkeypatch)
    inputs = gappy()
    res = gate(gate_dir, inputs=inputs, spec=ONE)
    doc = json.loads(render_json(res, git_commit="abc"))
    flagged: dict[str, D] = {}
    recorded = {x["label"]: x["result"]["shortfall"] for x in doc["runs"]}
    for e, v in zip(seen, res.verdicts, strict=True):
        mine = {
            j.label: r.shortfall
            for j, r in res.runs.items()
            if j.name == e.name and j.limits == "enforced"
        }
        assert e.shortfalls == mine  # every enforced run, also train and test folds
        assert {k: recorded[k] for k in mine} == {
            k: None if x is None else str(x) for k, x in mine.items()
        }
        over = {k: x for k, x in mine.items() if x is not None and x > D("0.01")}
        worst = max(over, key=lambda k: over[k])
        flag = (
            f"funding shortfall above 1% in {len(over)} of {len(mine)} runs, "
            f"worst {over[worst]}: {worst}"
        )
        assert flag in v.levels[0].flags and flag in "\n".join(verdict_lines(res))
        (entry,) = [x for x in doc["verdicts"] if x["name"] == v.name]
        assert flag in entry["levels"][0]["flags"]
        flagged.update(over)
    assert any("fold train" in k for k in flagged) and any("fold test" in k for k in flagged)
    # Each run's own value is the one of its report; the pair has the larger of two.
    for name in ("trend", "pair"):
        for window, (start, end) in res.windows.items():
            out = run_multi(
                inputs, res.configs.traders[name], limits(), benchmark_symbol="BCH", run_id="x",
                start=start, end=end, cash=D(100000), cost_config=cost_config("5"),
            ).enforced  # fmt: skip
            shares = [t.shortfall_share for t in out.report.traders.values()]
            known = [x for x in shares if x is not None]
            got = find(res, name, window, D(100000), "base", "enforced").shortfall
            assert len(known) == len(shares) and len(set(known)) == len(known)
            assert got == max(known)


def test_no_buys_have_no_shortfall(gate_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = captured(monkeypatch)
    spec = replace(ONE, grids={**SPEC.grids, "trend": ({"window": 500}, {"window": 501})})
    text = trader("trend").replace("window: 20", "window: 500")
    (gate_dir / "trend.yaml").write_text(f"traders:\n{text}", encoding="utf-8")
    half = text.replace("budget_share: 1", "budget_share: 0.5") + trader("momentum", "0.5")
    (gate_dir / "pair.yaml").write_text(f"traders:\n{half}", encoding="utf-8")
    res = gate(gate_dir, inputs=gappy(), spec=spec)
    assert set(seen[0].shortfalls.values()) == {None}
    assert not any("shortfall" in f for f in res.verdicts[0].levels[0].flags)
    pair = find(res, "pair", "full", D(100000), "base", "enforced")
    assert pair.shortfall is not None  # of the trader that bought


def test_grid_without_every_point_or_the_base_fails_criterion_4(
    gate_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configs = load_gate_configs(gate_dir, SYMBOLS, cost_config("5"), limits())

    def complete(*windows: int) -> bool:
        points = tuple({"window": w} for w in windows)
        spec = replace(ONE, end=date(2011, 6, 30), grids={"trend": points})  # without a fold
        g = gate_run._Gate(synthetic_inputs(), "BCH", configs, spec)
        c = judge(g.evidence("trend", D(100000), "enforced")).criteria[3]
        assert c.passed <= c.checks[2].passed
        return c.checks[2].passed

    assert complete(5, 20)
    assert not complete(5, 10)  # the base is window 20
    assert not complete(20, 20)
    real = gate_run._Gate.grid
    monkeypatch.setattr(gate_run._Gate, "grid", lambda self, name: real(self, name)[1:])
    assert not complete(5, 20)


def test_walk_forward_is_annualised_over_the_test_span(plain: GateResult) -> None:
    res = plain
    w = res.walk_forward[0]
    fold = res.folds[0]
    days = (fold.test[1] - fold.test[0]).days
    assert w.result.chained_return is not None and w.result.chained_benchmark is not None
    assert w.annualised == annualised(w.result.chained_return, days)
    assert w.annualised_benchmark == annualised(w.result.chained_benchmark, days)
    train = {
        dict(j.params)["window"]: r.metrics.sharpe
        for j, r in res.runs.items()
        if j.name == "trend" and "train" in j.window and j.limits == w.limits and j.cash == w.cash
    }
    best = max(train, key=lambda k: train[k] or D("-Infinity"))
    assert w.result.folds[0].chosen == {"window": best}
    check = res.verdicts[0].levels[0].enforced.criteria[4].checks[0]
    assert (check.value, check.benchmark) == (w.annualised, w.annualised_benchmark)


def test_annualised_is_a_cagr() -> None:
    value = annualised(D("0.21"), 1461)  # 4 years of 365.25 days
    assert value is not None and abs((1 + value) ** 4 - D("1.21")) < D("1e-25")
    assert annualised(D("0.1"), 0) is None


def test_oos_start_rolls_and_is_reported(gate_dir: Path, plain: GateResult) -> None:
    inputs = synthetic_inputs()
    planned = plain.windows["OOS"][0]
    bars = [b for b in inputs.bars["BCH"] if b.day != planned]
    res = gate(gate_dir, inputs=replace(inputs, bars={**inputs.bars, "BCH": bars}), spec=ONE)
    start = min(d for d in inputs.sessions if d > planned)
    assert res.windows["OOS"][0] == start
    assert res.rolls[0] == Roll("out-of-sample", planned, start)
    line = f"Rolled: out-of-sample from {planned} to {start}"
    assert line in render_markdown(res, git_commit="abc")
    assert json.loads(render_json(res, git_commit="abc"))["rolls"][0]["start"] == str(start)


def test_fold_rolls_are_in_the_result(gate_dir: Path) -> None:
    inputs, planned = synthetic_inputs(), date(2012, 1, 3)
    bars = [b for b in inputs.bars["BCH"] if b.day != planned]
    res = gate(gate_dir, inputs=replace(inputs, bars={**inputs.bars, "BCH": bars}), spec=ONE)
    assert res.rolls == (Roll("fold 1 test", planned, date(2012, 1, 4)),)
    assert res.folds[0].test[0] == date(2012, 1, 4)
    assert "Rolled: fold 1 test from 2012-01-03 to 2012-01-04" in verdict_lines(res)


def pinned(**kw: Any) -> PinnedSnapshot:
    return PINNED.model_copy(update=kw)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"snapshot": pinned(label="other")}, "is not the pinned other"),
        (
            {"snapshot": pinned(last_bars=PINNED.last_bars | {"AAA": date(2012, 3, 29)})},
            "the last bar of AAA is on 2012-03-30, pinned is 2012-03-29",
        ),
        ({"snapshot": pinned(last_bars={"AAA": END, "BBB": END})}, "exactly AAA, BBB, BCH"),
        (
            {"snapshot": pinned(last_bars=PINNED.last_bars | {"CCC": END})},
            "exactly AAA, BBB, BCH",
        ),
        ({"spec": replace(SPEC, end=date(2012, 4, 2))}, "stored data ends on 2012-03-30"),
    ],
)
def test_wrong_data_fails_before_any_run(
    gate_dir: Path, kw: dict[str, Any], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate_run, "run_checked", lambda *a, **k: pytest.fail("simulated"))
    monkeypatch.setattr(gate_run, "run_benchmark", lambda *a, **k: pytest.fail("simulated"))
    with pytest.raises(ValueError, match=message):
        gate(gate_dir, **kw)


def test_failed_ledger_check_aborts(gate_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object) -> None:
        raise ReconciliationError("broken")

    monkeypatch.setattr(multi_run, "reconcile_run", broken)
    with pytest.raises(ValueError, match=r"^trend window=.* enforced .*: broken$"):
        gate(gate_dir)


def test_config_errors(gate_dir: Path) -> None:
    half = f"traders:\n{trader('trend', '0.5')}"
    (gate_dir / "trend.yaml").write_text(half, encoding="utf-8")
    with pytest.raises(ValueError, match="one trend trader with share 1"):
        gate(gate_dir)
    (gate_dir / "trend.yaml").unlink()
    with pytest.raises(ValueError, match="no gate config for trend"):
        gate(gate_dir)
    off = f"traders:\n{trader('trend').replace('enabled: true', 'enabled: false')}"
    (gate_dir / "trend.yaml").write_text(off, encoding="utf-8")
    with pytest.raises(ValueError, match="trend: every gate trader must be enabled"):
        gate(gate_dir)


def test_snapshot_file(tmp_path: Path, gate_dir: Path) -> None:
    assert load_snapshot(gate_dir / "snapshot.yaml") == PINNED
    p = tmp_path / "snapshot.yaml"
    with pytest.raises(ValueError, match=r"^snapshot.yaml: cannot read file"):
        load_snapshot(p)
    for text in ("", "[", "snapshot: {label: x}", "snapshot: {label: '', last_bars: {}}",
                 "snapshot: {label: x, last_bars: {A: null}}",
                 "snapshot: {label: x, last_bars: {}, more: 1}"):  # fmt: skip
        p.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=r"^snapshot.yaml: "):
            load_snapshot(p)


def test_committed_snapshot_names_the_gate_instruments_and_is_a_template_until_filled() -> None:
    path = ROOT / "config/gate/snapshot.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["snapshot"]
    assert set(raw) == {"label", "last_bars"}
    assert list(raw["last_bars"]) == ["EUNL", "XMEU", "XACT-SVERIGE", "IS3N", "XGLE"]
    if None in (raw["label"], *raw["last_bars"].values()):
        with pytest.raises(ValueError, match="not filled in"):
            load_snapshot(path)
    else:  # T3.7f
        assert load_snapshot(path).label == raw["label"]


def test_reports_are_complete_and_deterministic(gate_dir: Path, plain: GateResult) -> None:
    res, again = plain, gate(gate_dir, spec=ONE)
    # A second run, also without the other cash level, gives the same runs in the same order.
    assert list(again.runs.items()) == [x for x in res.runs.items() if x[0].cash == 100000]
    assert [v.levels[0] for v in again.verdicts] == [v.levels[1] for v in res.verdicts]
    text = render_json(res, git_commit="abc")
    assert text == render_json(res, git_commit="abc") and text.endswith("}\n")
    doc = json.loads(text)
    assert doc["inputs"]["data_snapshot"] == SNAPSHOT and doc["inputs"]["git_commit"] == "abc"
    assert doc["inputs"]["last_bars"] == dict.fromkeys(SYMBOLS, str(END))
    assert set(doc["inputs"]["configs"]["costs"]) == {"base", "stress"}
    assert set(doc["inputs"]["configs"]["limits"]) == {"enforced", "monitor"}
    assert [x["label"] for x in doc["runs"]] == [j.label for j in res.runs]
    cagr = res.verdicts[0].levels[0].enforced.criteria[0].checks[0].value
    criterion = doc["verdicts"][0]["levels"][0]["enforced"]["criteria"][0]
    assert criterion["checks"][0]["value"] == str(cagr)  # exact
    assert isinstance(criterion["passed"], bool) and criterion["rule"].startswith("Return: ")
    assert criterion["status"] == ("PASS" if criterion["passed"] else "FAIL")
    md = render_markdown(res, git_commit="abc")
    assert md == render_markdown(res, git_commit="abc")
    assert md.endswith("|\n") and not md.endswith("\n\n")
    for part in (ALREADY_SEEN, "2008 is not covered", "Rolled windows: none", SNAPSHOT,
                 "## pair: reported only, cannot pass", "any pass is provisional"):  # fmt: skip
        assert part in md


def test_criteria_that_were_not_run_say_so_everywhere(plain: GateResult) -> None:
    doc = json.loads(render_json(plain, git_commit="abc"))
    for level in doc["verdicts"][2]["levels"]:
        for side in ("enforced", "monitor"):
            got = [(c["number"], c["status"], c["passed"]) for c in level[side]["criteria"]]
            assert got[3:6] == [(n, "not run", False) for n in (4, 5, 6)]
            assert all(x[1] in ("PASS", "FAIL") for x in got[:3] + got[6:])
    lines = verdict_lines(plain)
    at = lines.index("pair: reported only, cannot pass")
    pair = [x for x in lines[at + 1 :] if x.startswith("  ") and "SEK" in x]
    assert len(pair) == 2
    assert all(x.endswith(" criteria not run: 4, 5, 6") for x in pair)
    assert not any("PASS" in x or "FAIL" in x for x in lines[at:])
    md = render_markdown(plain, git_commit="abc")
    section = md[md.index("## pair: ") : md.index("## Criteria")]
    for n in (4, 5, 6):
        rows = [x for x in section.splitlines() if x.startswith(f"| {n} |")]
        assert len(rows) == 4 and all("not run" in x for x in rows)
        assert not any("PASS" in x or "FAIL" in x for x in rows)


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None


@pytest.fixture
def fake_cli(gate_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = synthetic_inputs()
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    monkeypatch.setattr(cli, "_session_factory", lambda: _FakeSession)
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    monkeypatch.setattr(cli, "load_inputs", lambda session, e, end, supplemental=(): inputs)
    monkeypatch.setattr(cli, "GATE_DIR", gate_dir)
    monkeypatch.setattr(cli, "GATE_SPEC", ONE)
    monkeypatch.setattr(cli, "_clean_commit", lambda: "abc")


def invoke(*args: str) -> tuple[int, str]:
    res = CliRunner().invoke(cli.app, ["gate", *args])
    return res.exit_code, res.output


@pytest.mark.usefixtures("fake_cli")
def test_cli(tmp_path: Path, gate_dir: Path) -> None:
    out = tmp_path / "out"
    code, output = invoke("--snapshot", SNAPSHOT, "--out", str(out))
    assert code == 0, output
    assert "trend: " in output and "pair: reported only, cannot pass" in output
    assert "Rolled windows: none" in output and f"Data snapshot: {SNAPSHOT}" in output
    doc = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    configs = doc["inputs"]["configs"]
    base = load_cost_config(ROOT / "config/costs.yaml").model_dump(mode="json")
    stress = load_cost_config(gate_dir / "costs-stress.yaml").model_dump(mode="json")
    assert configs["costs"] == {"base": base, "stress": stress} and base != stress
    enforced = load_risk_config(ROOT / "config/risk.yaml").model_dump(mode="json")
    loosened = {"trader_max_drawdown": "1", "system_max_drawdown": "1"}
    assert configs["limits"] == {"enforced": enforced, "monitor": enforced | loosened}
    assert doc["inputs"]["git_commit"] == "abc"
    assert (out / "gate.md").read_text(encoding="utf-8").startswith("# Phase 3 gate run")


@pytest.mark.usefixtures("fake_cli")
def test_cli_errors(tmp_path: Path, gate_dir: Path) -> None:
    out = tmp_path / "out"
    code, output = invoke("--snapshot", "wrong", "--out", str(out))
    assert code == 1 and "is not the committed" in output
    assert invoke("--out", str(out))[0] == 2  # the snapshot is required
    assert invoke("--snapshot", SNAPSHOT, "--show-snapshot")[0] == 2
    (gate_dir / "momentum.yaml").unlink()
    assert invoke("--snapshot", SNAPSHOT, "--out", str(out))[0] == 2
    assert not out.exists()


@pytest.mark.usefixtures("fake_cli")
def test_cli_refuses_before_loading_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> str:
        raise ValueError("the working tree differs")

    monkeypatch.setattr(cli, "_clean_commit", refuse)
    monkeypatch.setattr(cli, "load_inputs", lambda *a: pytest.fail("loaded"))
    monkeypatch.setattr(cli, "run_gate", lambda *a, **k: pytest.fail("ran"))
    code, output = invoke("--snapshot", SNAPSHOT, "--out", str(tmp_path / "out"))
    assert code == 1 and "the working tree differs" in output
    assert not (tmp_path / "out").exists()


@pytest.mark.usefixtures("fake_cli")
def test_cli_refuses_the_unfilled_template(
    tmp_path: Path, gate_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "snapshot: {label: null, last_bars: {AAA: null}}"
    (gate_dir / "snapshot.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setattr(cli, "load_inputs", lambda *a: pytest.fail("loaded"))
    code, output = invoke("--snapshot", SNAPSHOT, "--out", str(tmp_path / "out"))
    assert code == 1 and "not filled in" in output
    (gate_dir / "snapshot.yaml").write_text("[", encoding="utf-8")
    assert invoke("--snapshot", SNAPSHOT, "--out", str(tmp_path / "out"))[0] == 1


@pytest.mark.usefixtures("fake_cli")
@pytest.mark.parametrize("error", [InvalidOperation("bad"), RuntimeError("bad"), ValueError("bad")])
def test_cli_exits_1_on_run_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(*args: object, **kw: object) -> None:
        raise error

    monkeypatch.setattr(cli, "run_gate", fail)
    code, output = invoke("--snapshot", SNAPSHOT, "--out", str(tmp_path / "out"))
    assert code == 1 and "error: " in output and not (tmp_path / "out").exists()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    for name in ("src/a.py", "config/a.yaml", "docs/a.md"):
        (root / name).parent.mkdir(parents=True)
        (root / name).write_text("x\n", encoding="utf-8")
    (root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    monkeypatch.setattr(cli, "REPO_ROOT", root)
    monkeypatch.chdir(root)
    return root


def git(*args: str) -> str:
    who = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    done = subprocess.run(["git", *who, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def test_clean_commit(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repo.parent))
    with pytest.raises(ValueError, match="commit is unknown"):  # no repository
        cli._clean_commit()
    git("init", "-q")
    with pytest.raises(ValueError, match="commit is unknown"):  # no commit
        cli._clean_commit()
    git("add", "-A")
    git("commit", "-q", "-m", "x")
    assert cli._clean_commit() == git("rev-parse", "HEAD")
    (repo / "src/__pycache__").mkdir()
    for allowed in ("src/__pycache__/a.pyc", "docs/new.md", "notes.txt"):
        (repo / allowed).write_text("x", encoding="utf-8")
    assert cli._clean_commit()
    for untracked in ("src/new.py", "config/new.yaml"):
        (repo / untracked).write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="differs from its commit"):
            cli._clean_commit()
        (repo / untracked).unlink()
    for tracked in ("src/a.py", "config/a.yaml", "docs/a.md"):
        (repo / tracked).write_text("y", encoding="utf-8")
        with pytest.raises(ValueError, match="differs from its commit"):
            cli._clean_commit()
        git("add", "-A", "src", "config", "docs/a.md")
        with pytest.raises(ValueError, match="differs from its commit"):  # staged
            cli._clean_commit()
        git("reset", "-q", "--hard")
    assert cli._clean_commit()
    monkeypatch.chdir(repo / "src")
    with pytest.raises(ValueError, match="from the root"):
        cli._clean_commit()


@pytest.mark.parametrize("ignored_by", [".git/info/exclude", ".gitignore"])
def test_hidden_gate_config_is_refused(repo: Path, ignored_by: str) -> None:
    (repo / "config/gate").mkdir()
    (repo / "config/gate/trend.yaml").write_text("x", encoding="utf-8")
    if ignored_by == ".gitignore":
        (repo / ignored_by).write_text("hidden.yaml\n", encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "x")
    if ignored_by != ".gitignore":
        (repo / ignored_by).write_text("hidden.yaml\n", encoding="utf-8")
    assert cli._clean_commit()
    (repo / "config/gate/hidden.yaml").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match=r"does not track: config/gate/hidden\.yaml$"):
        cli._clean_commit()


def test_clean_commit_without_git(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(repo))
    with pytest.raises(ValueError, match="commit is unknown: FileNotFoundError"):
        cli._clean_commit()


@pytest.mark.usefixtures("fake_cli")
def test_show_snapshot_only_loads(
    tmp_path: Path, gate_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("_clean_commit", "load_snapshot", "run_gate"):
        monkeypatch.setattr(cli, name, lambda *a, **k: pytest.fail("not load-only"))
    (gate_dir / "snapshot.yaml").unlink()
    inputs = synthetic_inputs()
    bars = {**inputs.bars, "AAA": inputs.bars["AAA"][:-1]}
    monkeypatch.setattr(cli, "load_inputs", lambda *a: replace(inputs, bars=bars))
    res = CliRunner().invoke(cli.app, ["gate", "--show-snapshot", "--out", str(tmp_path / "out")])
    assert res.exit_code == 0 and not (tmp_path / "out").exists()
    path = tmp_path / "shown.yaml"
    path.write_text(res.stdout, encoding="utf-8")
    assert load_snapshot(path) == pinned(last_bars=PINNED.last_bars | {"AAA": date(2012, 3, 29)})


@pytest.mark.db
def test_cli_only_selects(
    ledger: Engine, tmp_path: Path, gate_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = synthetic_inputs()
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    with Session(ledger) as s, s.begin():
        for i in inputs.instruments:
            row = InstrumentRow(symbol=i.symbol, isin=i.isin, exchange=i.exchange)
            row.currency = i.currency
            s.add(row)
            s.flush()
            s.add_all(
                PriceRow(
                    instrument_id=row.id, date=b.day, open=b.open, high=b.high, low=b.low,
                    close=b.close, adj_close=b.adj_close, volume=b.volume, source="test",
                )
                for b in inputs.bars[i.symbol]
            )  # fmt: skip
        s.add_all(
            FxRateRow(base=x.base, quote=x.quote, date=x.day, rate=x.rate, source="test")
            for x in inputs.fx_rates
        )
    monkeypatch.setattr(cli, "_session_factory", lambda: sessionmaker(ledger))
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    monkeypatch.setattr(cli, "GATE_DIR", gate_dir)
    monkeypatch.setattr(cli, "GATE_SPEC", ONE)
    monkeypatch.setattr(cli, "_clean_commit", lambda: "abc")
    statements: list[str] = []

    def note(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(ledger, "before_cursor_execute", note)
    try:
        shown = CliRunner().invoke(cli.app, ["gate", "--show-snapshot"])
        assert len(statements) == 4  # prices of three instruments, FX
        (gate_dir / "snapshot.yaml").write_text(shown.stdout, encoding="utf-8")
        label = load_snapshot(gate_dir / "snapshot.yaml").label
        code, output = invoke("--snapshot", label, "--out", str(tmp_path / "out"))
    finally:
        event.remove(ledger, "before_cursor_execute", note)
    assert code == 0, output
    assert len(statements) == 8
    assert all(x.lstrip().upper().startswith("SELECT") for x in statements)
