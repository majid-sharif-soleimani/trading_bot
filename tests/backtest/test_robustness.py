from collections.abc import Iterable
from dataclasses import replace
from datetime import date
from decimal import Context as DecimalContext
from decimal import Decimal, localcontext
from functools import cache
from pathlib import Path

import pytest
from engine_helpers import cost_config, weekdays
from multi_helpers import limits
from run_helpers import BENCH, START, synthetic_inputs
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.backtest import multi_run
from tradingbot.backtest.multi_ledger import ReconciliationError
from tradingbot.backtest.robustness import (
    BenchmarkBars,
    Context,
    Fold,
    RobustnessResult,
    _best,
    crisis_breakdown,
    default_split,
    make_folds,
    parameter_sweep,
    run_robustness,
    split_windows,
    walk_forward,
)
from tradingbot.backtest.robustness_report import render_robustness_report
from tradingbot.backtest.run import StrategySpec, run_all
from tradingbot.data.universe import UniverseEntry
from tradingbot.risk import RiskConfig

END = date(2012, 3, 30)
CASH = Decimal(100000)
GRIDS = {
    "trend": tuple({"window": w} for w in (5, 10, 20)),
    "momentum": tuple({"lookback": lb, "top_n": n} for lb in (5, 20, 60) for n in (1, 2)),
}


def bars_on(days: Iterable[date]) -> BenchmarkBars:
    return BenchmarkBars("BCH", frozenset(days))


def ctx(risk: RiskConfig | None = None) -> Context:
    symbols = ("AAA", "BBB")
    return Context(
        synthetic_inputs(), BENCH.symbol, CASH, cost_config("5"), risk or limits(), symbols
    )


@cache
def default_robust() -> RobustnessResult:
    """Shared by the tests that only read it."""
    return robust(split=None)


def robust(**kw: object) -> RobustnessResult:
    if not kw:
        return default_robust()
    args: dict[str, object] = {"train_years": 1, "test_years": 1, "grids": GRIDS}
    args.update(kw)
    return run_robustness(
        synthetic_inputs(),
        ["buy_and_hold", "trend", "momentum"],
        benchmark_symbol=BENCH.symbol,
        start=START,
        end=END,
        cash=CASH,
        cost_config=cost_config("5"),
        **({"risk": limits()} | args),  # type: ignore[arg-type]
    )


def test_default_split_is_70_percent_session() -> None:
    days = [d for d in synthetic_inputs().sessions if START <= d <= END]
    assert default_split(synthetic_inputs().sessions, START, END) == days[int(0.7 * len(days))]


def test_split_windows_do_not_overlap() -> None:
    sessions = synthetic_inputs().sessions
    split = default_split(sessions, START, END)
    ins, oos, rolls = split_windows(sessions, START, END, split, bars_on(sessions))
    assert rolls == ()
    assert oos[0] == split
    assert ins[1] < split
    assert not {d for d in sessions if ins[0] <= d <= ins[1]} & {
        d for d in sessions if oos[0] <= d <= oos[1]
    }


@pytest.mark.parametrize("split", [date(2010, 1, 1), START, date(2013, 1, 1)])
def test_split_outside_window_raises(split: date) -> None:
    with pytest.raises(ValueError, match="split"):
        robust(split=split)


def test_split_rows_have_both_windows_and_benchmark() -> None:
    res = robust()
    assert [r.label for r in res.split.rows] == [
        "buy_and_hold",
        "trend",
        "momentum",
        "benchmark (BCH)",
    ]
    for r in res.split.rows:
        assert r.in_sample.start_value == r.out_sample.start_value == CASH
        assert r.in_sample.sessions > r.out_sample.sessions > 0


def test_sweep_runs_every_point_in_and_out_of_sample() -> None:
    res = robust()
    assert [s.strategy for s in res.sweeps] == ["trend", "momentum"]
    assert [len(s.points) for s in res.sweeps] == [3, 6]
    s = res.sweeps[0]
    assert all(p.in_sample.sessions != p.out_sample.sessions for p in s.points)
    sharpes = [p.in_sample.sharpe for p in s.points if p.in_sample.sharpe is not None]
    assert s.sharpe_range == (min(sharpes), max(sharpes))
    empty = parameter_sweep(ctx(), "buy_and_hold", (), (START, START), (START, START))
    assert empty.note is not None and not empty.points


def test_folds_with_partial_tail() -> None:
    days = weekdays(date(2010, 1, 4), date(2013, 6, 14))
    folds = make_folds(days, date(2010, 1, 4), date(2013, 6, 14), 2, 1, bars_on(days))
    assert [(f.train[0].year, f.test[0].year) for f in folds] == [(2010, 2012), (2011, 2013)]
    assert folds[1].test[1] == date(2013, 6, 14)  # partial tail kept (>= 20 sessions)
    assert folds[0].train[1] < folds[0].test[0]


def test_short_tail_is_dropped() -> None:
    days = weekdays(date(2010, 1, 4), date(2012, 1, 20))
    folds = make_folds(days, date(2010, 1, 4), date(2012, 1, 20), 1, 1, bars_on(days))
    assert [f.test[0].year for f in folds] == [2011]  # 2012 tail has 14 sessions


def test_walk_forward_selects_on_train_window_only() -> None:
    c = ctx()
    grid = GRIDS["momentum"]
    fold = make_folds(c.inputs.sessions, START, END, 1, 1, c.bench_bars())[0]
    train = [c.run_strategy("momentum", p, *fold.train).metrics.sharpe for p in grid]
    test = [c.run_strategy("momentum", p, *fold.test).metrics.sharpe for p in grid]
    best_train = train.index(max(s for s in train if s is not None))
    best_test = test.index(max(s for s in test if s is not None))
    assert best_train != best_test  # the data really separates the two winners
    result = walk_forward(c, "momentum", grid, [fold])
    assert result.folds[0].chosen == grid[best_train]
    assert result.folds[0].test.sharpe == test[best_train]
    assert result.chained_return == result.folds[0].test.total_return
    assert result.folds[0].benchmark.start_value == CASH


def test_walk_forward_in_result() -> None:
    res = robust()
    assert [w.strategy for w in res.walk_forward] == ["trend", "momentum"]
    assert all(len(w.folds) == 1 for w in res.walk_forward)


def test_crisis_covered_and_not_covered() -> None:
    inputs = synthetic_inputs()
    run = run_all(
        inputs,
        [StrategySpec("buy_and_hold")],
        benchmark_symbol="BCH",
        start=START,
        end=END,
        cash=CASH,
        cost_config=cost_config("5"),
    )
    rows = crisis_breakdown(
        [(s.label, s.result.equity_curve) for s in (*run.strategies, run.benchmark)],
        [
            ("inside", date(2011, 6, 1), date(2011, 8, 31)),
            ("weekend end", date(2011, 10, 1), date(2012, 3, 31)),
            ("partial", date(2012, 1, 1), date(2012, 6, 30)),
            ("before", date(2008, 1, 1), date(2009, 3, 31)),
            ("at start", START, date(2011, 2, 28)),
        ],
    )
    inside, weekend, partial, before, at_start = rows
    assert inside.covered and [s[0] for s in inside.stats] == ["buy_and_hold", "benchmark (BCH)"]
    curve = {p.session: p.total_value_sek for p in run.benchmark.result.equity_curve}
    base = curve[max(d for d in curve if d < date(2011, 6, 1))]
    last = curve[max(d for d in curve if d <= date(2011, 8, 31))]
    assert abs(inside.stats[1][1] - (last / base - 1)) < Decimal("1e-12")
    assert weekend.covered  # 2012-03-31 is a Saturday after the last session
    assert not partial.covered and partial.covered_range == (date(2012, 1, 2), END)
    assert not before.covered and before.covered_range is None
    assert not at_start.covered  # no session before the first one to use as base


def test_report_sections_escape_and_determinism() -> None:
    res = robust()
    html = render_robustness_report(res, cost_file="<b>costs.yaml", risk_file="r.yaml")
    for h in ("Out-of-sample split", "Parameter sweep", "Walk-forward", "Crisis periods"):
        assert f"<h2>{h}</h2>" in html
    assert "&lt;b&gt;costs.yaml" in html and "<b>costs" not in html
    assert "Not covered" in html
    assert html == render_robustness_report(
        robust(split=None), cost_file="<b>costs.yaml", risk_file="r.yaml"
    )


runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None


@pytest.fixture
def fake_data(monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = synthetic_inputs()
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    monkeypatch.setattr(cli, "_session_factory", lambda: _FakeSession)
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    monkeypatch.setattr(cli, "load_inputs", lambda session, e, end, supplemental=(): inputs)


def invoke(tmp_path: Path, *args: str) -> tuple[int, str, Path]:
    out = tmp_path / "r.html"
    files = ["--costs", str(ROOT / "config/costs.yaml"), "--risk", str(ROOT / "config/risk.yaml")]
    res = runner.invoke(cli.app, ["robustness", "--out", str(out), *files, *args])
    return res.exit_code, res.output, out


@pytest.mark.usefixtures("fake_data")
def test_cli_happy_path(tmp_path: Path) -> None:
    code, output, out = invoke(tmp_path, "--train-years", "1")
    assert code == 0, output
    assert "<h2>Walk-forward</h2>" in out.read_text(encoding="utf-8")
    for line in ("Out-of-sample split", "Parameter sweep", "Walk-forward", "Crisis periods"):
        assert line in output


@pytest.mark.usefixtures("fake_data")
@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["--strategy", "nope"], 2),
        (["--train-years", "0"], 2),
        (["--split", "bad"], 2),
        (["--symbols", "NOPE"], 2),
        (["--risk", "missing.yaml"], 2),
        (["--cash", "100.001"], 2),
        (["--split", "2030-01-01"], 1),
    ],
)
def test_cli_bad_input(tmp_path: Path, args: list[str], code: int) -> None:
    got, output, out = invoke(tmp_path, *args)
    assert got == code
    assert "error:" in output
    assert not out.exists()


def test_chained_return_over_three_folds() -> None:
    c = ctx()
    folds = [
        Fold((date(2011, 1, 3), date(2011, 6, 30)), (date(2011, 7, 1), date(2011, 9, 30))),
        Fold((date(2011, 4, 1), date(2011, 9, 30)), (date(2011, 10, 3), date(2011, 12, 30))),
        Fold((date(2011, 7, 1), date(2011, 12, 30)), (date(2012, 1, 2), END)),
    ]
    res = walk_forward(c, "trend", GRIDS["trend"], folds)
    assert len(res.folds) == 3
    with localcontext(DecimalContext(prec=50)):
        strat = bench = Decimal(1)
        for f in res.folds:
            strat *= 1 + f.test.total_return
            bench *= 1 + f.benchmark.total_return
        assert res.chained_return == strat - 1
        assert res.chained_benchmark == bench - 1


def test_best_ties_and_all_none() -> None:
    base = robust().split.rows[0].in_sample
    mk = lambda x: replace(base, sharpe=x)  # noqa: E731
    assert _best([mk(Decimal(1)), mk(Decimal(2)), mk(Decimal(2))]) == 1  # tie: first wins
    assert _best([mk(None), mk(Decimal(-1)), mk(Decimal(-2))]) == 1  # None ranks lowest
    assert _best([mk(None), mk(None)]) == 0


@pytest.mark.usefixtures("fake_data")
def test_cli_write_error_exits_1(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    code, output, _ = invoke(tmp_path, "--train-years", "1", "--out", str(blocker / "r.html"))
    assert code == 1
    assert "error:" in output


def test_sub_runs_equal_the_unlimited_engine_when_no_limit_binds() -> None:
    plain = run_all(
        synthetic_inputs(),
        [StrategySpec("momentum", {"lookback": 20}, symbols=["AAA", "BBB"])],
        benchmark_symbol="BCH",
        start=START,
        end=END,
        cash=CASH,
        cost_config=cost_config("5"),
    ).strategies[0]
    sub = ctx().run_strategy("momentum", {"lookback": 20}, START, END)
    assert sub.metrics == plain.metrics
    assert sub.curve == plain.result.equity_curve


def test_limits_are_enforced_in_every_section() -> None:
    res = robust(risk=limits(system_max_drawdown="0.01"))
    for stage in ("full", "split in-sample", "sweep in-sample", "walk-forward train"):
        assert any(t.startswith(f"{stage}: ") and "rule 4 system" in t for t in res.trips)
    assert robust().trips == ()
    html = render_robustness_report(res, cost_file="c", risk_file="r")
    assert "rule 4 system" in html and "system_max_drawdown" in html


def test_symbols_restrict_the_universe_and_may_hold_the_benchmark() -> None:
    res = robust(symbols=["BCH", "AAA"])
    assert res.symbols == ("AAA", "BCH")
    assert res.split.rows[1].in_sample != robust().split.rows[1].in_sample
    with pytest.raises(ValueError, match="unknown symbols: NOPE"):
        robust(symbols=["NOPE"])


def test_a_failed_ledger_check_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object) -> None:
        raise ReconciliationError("broken")

    monkeypatch.setattr(multi_run, "reconcile_run", broken)
    with pytest.raises(ValueError, match=r"full: strategy buy_and_hold .*: broken"):
        robust(split=None)
