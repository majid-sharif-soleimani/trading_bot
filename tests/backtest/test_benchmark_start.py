"""The benchmark must have a bar on the first session of every window."""

import re
from collections.abc import Iterable
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from engine_helpers import cost_config, weekdays
from multi_helpers import limits
from run_helpers import BENCH, START, synthetic_inputs
from test_multi_cli import RISK, TRADERS, write
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.backtest import multi_run
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.backtest.multi_run import MultiBacktest, run_multi
from tradingbot.backtest.robustness import (
    BenchmarkBars,
    Fold,
    RobustnessResult,
    Roll,
    make_folds,
    run_robustness,
    split_windows,
)
from tradingbot.backtest.run import SeriesRun, StrategySpec, run_all, run_benchmark, run_series
from tradingbot.data.universe import UniverseEntry
from tradingbot.risk.config import load_risk_config
from tradingbot.traders.config import load_traders

END = date(2012, 3, 30)
LATE = date(2011, 3, 1)  # first stored benchmark bar in `late`
CASH = D(100000)
COSTS = Path(__file__).resolve().parents[2] / "config" / "costs.yaml"
GRIDS = {"trend": ({"window": 5}, {"window": 10})}
ERROR = (
    "benchmark BCH has no bar on 2011-01-03, the first session of the window with start "
    "2011-01-01; its first stored bar is 2011-03-01"
)


def without(lo: date, hi: date) -> BacktestInputs:
    inputs = synthetic_inputs()
    bars = [b for b in inputs.bars["BCH"] if not lo <= b.day <= hi]
    return replace(inputs, bars={**inputs.bars, "BCH": bars})


def late() -> BacktestInputs:
    return without(START, date(2011, 2, 28))


def single(inputs: BacktestInputs, start: date) -> object:
    return run_all(inputs, [StrategySpec("buy_and_hold")], benchmark_symbol="BCH",
                   start=start, end=END, cash=CASH, cost_config=cost_config())  # fmt: skip


def one_series(inputs: BacktestInputs, start: date) -> object:
    return run_series(inputs, StrategySpec("buy_and_hold"), benchmark_symbol="BCH",
                      start=start, end=END, cash=CASH, cost_config=cost_config())  # fmt: skip


def bench(inputs: BacktestInputs, start: date) -> SeriesRun:
    return run_benchmark(inputs, "BCH", start=start, end=END, cash=CASH, cost_config=cost_config())


def multi(inputs: BacktestInputs, start: date, tmp_path: Path) -> MultiBacktest:
    configs = load_traders(write(tmp_path), ["AAA", "BBB", "BCH"]).traders
    return run_multi(inputs, configs, load_risk_config(RISK), benchmark_symbol="BCH", run_id="r",
                     start=start, end=END, cash=CASH, cost_config=cost_config())  # fmt: skip


def robust(inputs: BacktestInputs, start: date, split: date | None = None) -> RobustnessResult:
    return run_robustness(inputs, ["buy_and_hold", "trend"], benchmark_symbol="BCH",
                          start=start, end=END, cash=CASH, cost_config=cost_config(), split=split,
                          risk=limits(), train_years=1, test_years=1, grids=GRIDS)  # fmt: skip


@pytest.mark.parametrize("path", [single, one_series, bench, robust])
def test_runs_raise_before_the_first_bar(path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match=f"^{re.escape(ERROR)}$"):
        path(late(), date(2011, 1, 1))


def test_multi_raises_before_any_simulation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(multi_run, "run_multi_backtest", lambda **kw: pytest.fail("simulated"))
    with pytest.raises(ValueError, match=f"^{re.escape(ERROR)}$"):
        multi(late(), date(2011, 1, 1), tmp_path)


def test_a_gap_or_no_bars_at_all_raise_too() -> None:
    day = date(2011, 6, 1)
    with pytest.raises(ValueError, match=r"no bar on 2011-06-01.* first stored bar is 2011-01-03"):
        single(without(day, day), day)
    with pytest.raises(ValueError, match=r"no bar on 2011-06-01.* it has no stored bars"):
        single(without(START, END), day)


def test_single_and_multi_start_exactly_on_the_first_session(tmp_path: Path) -> None:
    run = run_all(late(), [StrategySpec("trend", {"window": 5})], benchmark_symbol="BCH",
                  start=LATE, end=END, cash=CASH, cost_config=cost_config())  # fmt: skip
    mb = multi(late(), LATE, tmp_path)
    singles = [*run.strategies, run.benchmark, mb.benchmark]
    curves = [x.result.equity_curve for x in singles]
    curves += [mb.enforced.result.equity_curve, mb.monitor.result.equity_curve]
    assert {c[0].session for c in curves} == {LATE}
    assert run.start == mb.start == LATE
    # The requested start is the first session even when the benchmark misses a later one.
    gap = without(date(2011, 3, 2), date(2011, 3, 4))
    assert bench(gap, LATE).result.equity_curve[0].session == LATE


def test_split_rolls_forward_and_shares_the_start() -> None:
    split, rolled = date(2011, 10, 3), date(2011, 10, 6)
    inputs = without(split, date(2011, 10, 5))
    res = robust(inputs, START, split)
    sp = res.split
    assert sp.split == split
    assert sp.in_sample == (START, date(2011, 9, 30))  # its end does not move
    assert sp.out_sample == (rolled, END)
    assert res.rolls[0] == Roll("out-of-sample", split, rolled) and sp.rolls == res.rolls[:1]
    sessions = [d for d in inputs.sessions if rolled <= d <= END]
    assert {r.out_sample.sessions for r in sp.rows} == {len(sessions)}
    assert [p.out_sample.sessions for s in res.sweeps for p in s.points] == [len(sessions)] * 2
    expected = run_benchmark(inputs, "BCH", start=rolled, end=END, cash=CASH,
                             cost_config=cost_config())  # fmt: skip
    assert sp.rows[-1].out_sample == expected.metrics


def test_folds_roll_forward_and_share_the_start() -> None:
    rolled = date(2012, 1, 6)  # the nominal test start is 2012-01-03
    inputs = without(date(2012, 1, 3), date(2012, 1, 5))
    res = robust(inputs, START)
    ((fold,),) = [w.folds for w in res.walk_forward]
    assert res.rolls == (Roll("fold 1 test", date(2012, 1, 3), rolled),) == fold.fold.rolls
    assert fold.fold.train == (START, date(2012, 1, 2))
    assert fold.fold.test == (rolled, END)
    assert fold.test.sessions == fold.benchmark.sessions


SESSIONS = synthetic_inputs().sessions
TAIL = [d for d in SESSIONS if d >= date(2012, 1, 3)]  # an incomplete test fold of 64 sessions


def folds(missing: Iterable[date], end: date = END) -> list[Fold]:
    bench_bars = BenchmarkBars("BCH", frozenset(SESSIONS) - set(missing))
    return make_folds(SESSIONS, START, end, 1, 1, bench_bars)


def test_train_start_rolls() -> None:
    (fold,) = folds({START})
    assert fold.train[0] == date(2011, 1, 4)
    assert fold.rolls == (Roll("fold 1 train", START, date(2011, 1, 4)),)
    assert folds(()) == [Fold((START, date(2012, 1, 2)), (TAIL[0], END))]


def test_incomplete_tail_is_dropped_when_short_after_rolling_or_without_a_bar() -> None:
    (kept,) = folds(TAIL[:-20])
    assert kept.test == (TAIL[-20], END)
    assert folds(TAIL[:-19]) == folds(TAIL) == []
    res = robust(without(TAIL[0], END), START, date(2011, 6, 1))  # not aborted
    assert res.walk_forward[0].folds == () and res.rolls == ()


def test_complete_test_fold_and_train_window_raise_when_short_after_rolling() -> None:
    end = date(2013, 1, 2)
    days = weekdays(START, end)  # train 2011, complete test fold 2012
    test = [d for d in days if d >= date(2012, 1, 3)]

    def complete(missing: list[date]) -> list[Fold]:
        bench_bars = BenchmarkBars("BCH", frozenset(days) - set(missing))
        return make_folds(days, START, end, 1, 1, bench_bars)

    assert complete(test[:-20])[0].test == (test[-20], end)
    for missing, left in ((test[:-19], 19), (test, 0)):
        with pytest.raises(
            ValueError,
            match=r"^fold 1 test window 2012-01-03\.\.2013-01-02: benchmark BCH has no bar on "
            rf"2012-01-03; its first stored bar is 2011-01-03; {left} sessions are left, "
            r"at least 20 are needed$",
        ):
            complete(missing)
    train = [d for d in days if d < date(2012, 1, 3)]
    assert complete(train[:-20])[0].train == (train[-20], train[-1])
    with pytest.raises(ValueError, match=r"^fold 1 train window .* first stored bar is 2011-12-07"):
        complete(train[:-19])


def test_split_sides_raise_when_short_after_rolling_but_not_as_planned() -> None:
    split = TAIL[0]
    with pytest.raises(ValueError, match=r"^out-of-sample window .* 19 sessions are left"):
        robust(without(split, TAIL[-20]), START, split)
    early = SESSIONS[30]
    bench_bars = BenchmarkBars("BCH", frozenset(SESSIONS[11:]))
    with pytest.raises(ValueError, match=r"^in-sample window .* 19 sessions are left"):
        split_windows(SESSIONS, START, END, early, bench_bars)
    # A short side that does not roll is the caller's choice.
    (_, oos, rolls) = split_windows(
        SESSIONS, START, END, TAIL[-5], BenchmarkBars("BCH", frozenset(SESSIONS))
    )
    assert oos == (TAIL[-5], END) and rolls == ()


def test_roll_is_logged_with_symbol_and_first_bar(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    folds({START})
    assert (
        "fold 1 train window 2011-01-03..2012-01-02: benchmark BCH has no bar on 2011-01-03; "
        "its first stored bar is 2011-01-04; the window starts on 2011-01-04" in caplog.text
    )


@pytest.mark.parametrize("command", ["backtest", "multi-backtest", "robustness"])
def test_cli_exits_1_without_a_report(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeSession:
        def __enter__(self) -> "FakeSession":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    inputs, out = late(), tmp_path / "r.html"
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    monkeypatch.setattr(cli, "_session_factory", lambda: FakeSession)
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    monkeypatch.setattr(cli, "load_inputs", lambda session, e, end, supplemental=(): inputs)
    args = [command, "--start", "2011-01-01", "--costs", str(COSTS), "--out", str(out)]
    if command == "multi-backtest":
        args += ["--traders", str(write(tmp_path, TRADERS)), "--risk", str(RISK)]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 1
    assert ERROR in " ".join(res.output.split())
    assert not out.exists()
