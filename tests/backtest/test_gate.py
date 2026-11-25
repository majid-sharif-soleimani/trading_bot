"""Gate verdict code against docs/design/gate-protocol.md, on numbers only."""

from collections.abc import Callable
from dataclasses import replace
from decimal import Context
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from tradingbot.backtest.gate import (
    RULES,
    Evidence,
    RunStats,
    Verdict,
    Versus,
    Windows,
    judge,
    verdict,
)

PROTOCOL = Path(__file__).resolve().parents[2] / "docs" / "design" / "gate-protocol.md"
BENCH = RunStats(D("0.10"), D("0.40"), D("0.80"))
GOOD = RunStats(D("0.12"), D("0.20"), D("0.90"))
HEADLINE = D(100000)
TINY = D("1e-45")  # far below the 28 digits of the default decimal context


def up(x: str) -> D:
    return Context(prec=99).add(D(x), TINY)


def down(x: str) -> D:
    return Context(prec=99).subtract(D(x), TINY)


def windows(full: RunStats = GOOD, oos: RunStats = GOOD) -> Windows:
    return Windows(Versus(full, BENCH), Versus(oos, BENCH))


def evidence(**kw: object) -> Evidence:
    base = Evidence(
        name="trend",
        cash=HEADLINE,
        base=windows(),
        ledger_clean=True,
        grid=tuple((f"p{i}", windows()) for i in range(4)),
        expected_grid=("p0", "p1", "p2", "p3"),
        base_label="p2",
        walk_forward=(D("0.10"), D("0.10")),
        stress=windows(),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def failed(e: Evidence) -> list[int]:
    return [c.number for c in judge(e).criteria if not c.passed]


def stats(**kw: object) -> RunStats:
    return replace(GOOD, **kw)  # type: ignore[arg-type]


def both(**kw: object) -> list[Windows]:
    """The changed run in the full window only, then in the OOS window only."""
    return [windows(full=stats(**kw)), windows(oos=stats(**kw))]


def test_all_good_passes_with_seven_criteria() -> None:
    j = judge(evidence())
    assert [c.number for c in j.criteria] == [1, 2, 3, 4, 5, 6, 7]
    assert [c.rule for c in j.criteria] == [RULES[n] for n in range(1, 8)]
    assert j.met and all(c.passed for c in j.criteria)


def test_rule_text_is_the_protocol() -> None:
    text = PROTOCOL.read_text(encoding="utf-8")
    for n in range(1, 8):
        assert f"{n}. {RULES[n]}" in text.replace("**", "")


@pytest.mark.parametrize("i", [0, 1])
def test_return_at_benchmark_minus_one_point(i: int) -> None:
    assert failed(evidence(base=both(cagr=D("0.09"))[i])) == []
    assert failed(evidence(base=both(cagr=down("0.09"))[i])) == [1]


def test_no_rounding_of_the_return_limit() -> None:
    b = replace(BENCH, cagr=up("0.1"))  # limit 0.09 + TINY needs more than 28 digits
    w = Windows(Versus(stats(cagr=D("0.09")), b), Versus(GOOD, b))
    assert failed(evidence(base=w)) == [1]
    w = Windows(Versus(stats(cagr=up("0.09")), b), Versus(GOOD, b))
    assert failed(evidence(base=w)) == []


def test_full_drawdown_at_three_quarters() -> None:
    assert failed(evidence(base=windows(full=stats(max_drawdown=D("0.30"))))) == []
    assert failed(evidence(base=windows(full=stats(max_drawdown=up("0.30"))))) == [2]


def test_oos_drawdown_strictly_below() -> None:
    assert failed(evidence(base=windows(oos=stats(max_drawdown=down("0.40"))))) == []
    assert failed(evidence(base=windows(oos=stats(max_drawdown=D("0.40"))))) == [2]


@pytest.mark.parametrize("i", [0, 1])
def test_equal_sharpe_fails(i: int) -> None:
    assert failed(evidence(base=both(sharpe=D("0.80"))[i])) == [3]
    assert failed(evidence(base=both(sharpe=up("0.80"))[i])) == []


@pytest.mark.parametrize("i", [0, 1])
@pytest.mark.parametrize(("field", "n"), [("cagr", 1), ("max_drawdown", 2), ("sharpe", 3)])
@pytest.mark.parametrize("bad", [None, D("NaN")])
def test_undefined_metric_fails_on_either_side(i: int, field: str, n: int, bad: D | None) -> None:
    assert failed(evidence(base=both(**{field: bad})[i])) == [n]
    sides = [Versus(GOOD, BENCH), Versus(GOOD, BENCH)]
    sides[i] = Versus(GOOD, replace(BENCH, **{field: bad}))  # type: ignore[arg-type]
    assert failed(evidence(base=Windows(*sides))) == [n]


def test_checks_hold_both_values_and_the_limit() -> None:
    full, oos = judge(evidence()).criteria[0].checks
    assert (full.value, full.benchmark, full.limit, full.passed) == (
        D("0.12"), D("0.10"), D("0.090"), True,
    )  # fmt: skip
    assert (full.what, oos.what) == ("full CAGR", "OOS CAGR")
    dd = judge(evidence()).criteria[1].checks
    assert [c.limit for c in dd] == [D("0.3000"), D("0.40")]


def with_grid(good: int, bad: int = 0, how: Callable[[], Windows] = windows) -> Evidence:
    points = [windows()] * good + [how()] * bad
    grid = tuple((f"p{i}", w) for i, w in enumerate(points))
    return evidence(grid=grid, expected_grid=tuple(label for label, _ in grid))


def test_grid_share_of_points() -> None:
    def bad() -> Windows:
        return windows(oos=stats(sharpe=D("0.1")))

    assert failed(with_grid(3, 1, bad)) == []  # exactly 75%
    assert failed(with_grid(74, 26, bad)) == [4]
    assert failed(with_grid(75, 25, bad)) == []
    assert failed(with_grid(3, 2, bad)) == [4]  # 3 of 5
    assert failed(evidence(grid=())) == [4]


def test_grid_cagr_range() -> None:
    def high(x: D) -> Evidence:
        return with_grid(3, 1, lambda: windows(full=stats(cagr=x)))

    assert failed(high(D("0.15"))) == []  # 12% to 15%
    assert failed(high(up("0.15"))) == [4]


def test_grid_range_uses_every_point_and_fails_on_none() -> None:
    one_low = with_grid(4, 1, lambda: windows(full=stats(cagr=D("0.08"))))  # 80% of points meet 1-3
    assert failed(one_low) == [4]
    none = with_grid(4, 1, lambda: windows(full=stats(cagr=None)))
    assert failed(none) == [4]
    oos_only = with_grid(4, 1, lambda: windows(oos=stats(cagr=D("0.50"))))  # not the full window
    assert failed(oos_only) == []


@pytest.mark.parametrize(
    "labels",
    [
        ("p0", "p1", "p2"),  # missing
        ("p0", "p1", "p2", "p2"),  # a duplicate instead of a point
        ("p0", "p1", "p2", "p3", "p3"),  # a duplicate on top
        ("p0", "p1", "p2", "p3", "p4"),  # not in the grid
        ("p0", "p1", "p3", "p9"),
    ],
)
def test_grid_needs_every_expected_point_once(labels: tuple[str, ...]) -> None:
    e = evidence(grid=tuple((x, windows()) for x in labels))
    assert failed(e) == [4]
    assert [c.passed for c in judge(e).criteria[3].checks] == [True, True, False]


def test_grid_needs_the_base_and_no_expected_duplicates() -> None:
    assert failed(evidence(base_label="other")) == [4]
    assert failed(evidence(base_label="")) == [4]
    twice = evidence(grid=(("p2", windows()),) * 2, expected_grid=("p2", "p2"))
    assert failed(twice) == [4]
    assert failed(evidence(expected_grid=("p3", "p2", "p1", "p0"))) == []  # the order is free


MISSING = {"grid": (), "walk_forward": None, "stress": None}


def test_a_candidate_without_evidence_fails() -> None:
    for n, (key, value) in enumerate(MISSING.items(), 4):
        e = evidence(**{key: value})
        assert failed(e) == [n]
        criterion = judge(e).criteria[n - 1]
        assert criterion.status == "FAIL" and criterion.checks[0].note == "missing"


def test_reported_only_criteria_without_evidence_are_not_run() -> None:
    j = judge(evidence(name="pair", **MISSING))
    assert [c.status for c in j.criteria] == ["PASS"] * 3 + ["not run"] * 3 + ["PASS"]
    assert failed(evidence(name="pair", **MISSING)) == [4, 5, 6] and not j.met


def test_walk_forward_boundary_and_none() -> None:
    assert failed(evidence(walk_forward=(D("0.09"), D("0.10")))) == []
    assert failed(evidence(walk_forward=(down("0.09"), D("0.10")))) == [5]
    assert failed(evidence(walk_forward=(None, D("0.10")))) == [5]
    assert failed(evidence(walk_forward=(D("0.10"), None))) == [5]


def test_stress_uses_criteria_1_to_3() -> None:
    for kw in ({"cagr": D("0.01")}, {"max_drawdown": D("0.50")}, {"sharpe": D("0.80")}):
        for w in both(**kw):
            assert failed(evidence(stress=w)) == [6]
    # A trip under stress costs is reported but criterion 6 is only 1-3.
    assert failed(evidence(stress=windows(full=stats(trips=("rule 4",))))) == []


@pytest.mark.parametrize("i", [0, 1])
def test_trip_in_either_window_fails(i: int) -> None:
    assert failed(evidence(base=both(trips=("rule 3 trend 2020-03-12",))[i])) == [7]


def test_unclean_ledger_fails() -> None:
    assert failed(evidence(ledger_clean=False)) == [7]


# --- cash levels, flags and eligibility

LEVELS = (D(25000), D(50000), D(100000), D(250000))


def run(
    failing: set[int],
    name: str = "trend",
    monitor_failing: set[int] | None = None,
    **kw: object,
) -> Verdict:
    def side(bad: set[int]) -> dict[D, Evidence]:
        return {
            c: evidence(name=name, cash=c, base=windows(full=stats(sharpe=D(0))), **kw)
            if int(c) in bad
            else evidence(name=name, cash=c, **kw)
            for c in LEVELS
        }

    bad_monitor = failing if monitor_failing is None else monitor_failing
    return verdict(name, side(failing), side(bad_monitor), headline=HEADLINE)


@pytest.mark.parametrize(
    ("failing", "passing"),
    [
        (set(), [25000, 50000, 100000, 250000]),
        ({25000}, [50000, 100000, 250000]),
        ({50000}, [100000, 250000]),  # 25k meets the criteria but is cut off
        ({250000}, [25000, 50000, 100000]),
        ({50000, 250000}, [100000]),
        ({100000}, []),  # no other level rescues the headline
    ],
)
def test_contiguous_cash_levels(failing: set[int], passing: list[int]) -> None:
    v = run(failing)
    assert [int(x.cash) for x in v.levels if x.passed] == passing
    assert v.passed is bool(passing)
    assert [int(x.cash) for x in v.levels if not x.enforced.met] == sorted(failing)


@pytest.mark.parametrize("name", ["pair", "diagnostic-momentum-top1", "other"])
def test_only_candidates_can_pass(name: str) -> None:
    v = run(set(), name=name)
    assert not v.eligible and not v.passed and not any(x.passed for x in v.levels)
    assert all(x.enforced.met for x in v.levels)  # the numbers alone would pass


def test_monitor_cannot_rescue_and_is_flagged() -> None:
    v = run({100000}, monitor_failing=set())
    assert not v.passed and not any(x.passed for x in v.levels)
    level = v.levels[2]
    assert level.monitor.met and not level.enforced.met
    assert level.flags == ("monitor verdict differs from enforced: criteria 3",)
    assert not v.levels[0].flags


def test_monitor_fail_does_not_fail_enforced_but_is_flagged() -> None:
    v = run(set(), monitor_failing={100000})
    assert v.passed and v.levels[2].flags


def flags(**kw: Any) -> tuple[str, ...]:
    v = run(set(), **kw)
    assert v.passed  # a flag for decision-maker, not a criterion
    assert len({x.flags for x in v.levels}) == 1
    return v.levels[0].flags


def test_shortfall_flag() -> None:
    assert flags(shortfalls={"a": D("0.01"), "b": None, "c": D(0)}) == ()
    assert flags(shortfalls={"a": up("0.01"), "b": None}) == (
        f"funding shortfall above 1% in 1 of 2 runs, worst {up('0.01')}: a",
    )
    assert flags(shortfalls={"a": D("0.02"), "b": D("0.2"), "c": D("0.03")}) == (
        "funding shortfall above 1% in 3 of 3 runs, worst 0.2: b",
    )


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "sNaN"])
def test_non_finite_shortfall_is_the_worst(bad: str) -> None:
    (flag,) = flags(shortfalls={"a": D("0.5"), "b": D(bad)})
    assert flag == f"funding shortfall above 1% in 2 of 2 runs, worst {bad}: b"


def test_other_trips_flag_count_and_labels() -> None:
    trips = {"g1": ("rule 4 system 2020-03-12",), "g2": (), "w1": ("rule 3 trend 2021-01-04",)}
    assert flags(other_trips=trips) == ("rule 3 or 4 trips outside criterion 7 in 2 runs: g1; w1",)
    assert run(set(), other_trips=trips).levels[0].other_trips == {
        "g1": ("rule 4 system 2020-03-12",),
        "w1": ("rule 3 trend 2021-01-04",),
    }
    assert flags(other_trips={"g2": ()}) == ()


def test_flags_come_from_the_enforced_runs() -> None:
    noisy = {HEADLINE: evidence(shortfalls={"a": D(1)}, other_trips={"a": ("rule 4",)})}
    quiet = {HEADLINE: evidence()}
    assert verdict("trend", quiet, noisy, headline=HEADLINE).levels[0].flags == ()
    level = verdict("trend", noisy, quiet, headline=HEADLINE).levels[0]
    assert len(level.flags) == 2 and level.passed


def test_headline_and_levels_must_match() -> None:
    e = {D(50000): evidence(cash=D(50000))}
    with pytest.raises(ValueError, match="headline"):
        verdict("trend", e, e, headline=HEADLINE)
    h = {HEADLINE: evidence()}
    with pytest.raises(ValueError, match="levels"):
        verdict("trend", h, h | e, headline=HEADLINE)
    with pytest.raises(ValueError, match="evidence"):
        verdict("momentum", h, h, headline=HEADLINE)
