"""Verdict of the Phase 3 gate (docs/design/gate-protocol.md). Pure: numbers in, verdicts out.

Nothing is rounded before a comparison. An undefined (None or non-finite) value fails its check.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Context, Decimal, Inexact, localcontext
from typing import TypeGuard

CANDIDATES = ("trend", "momentum")  # nothing else can pass
RETURN_MARGIN = Decimal("0.010")  # 1.0 percentage points
DRAWDOWN_FACTOR = Decimal("0.75")
GRID_SHARE = Decimal("0.75")
MAX_CAGR_RANGE = Decimal("0.030")  # 3.0 percentage points
MAX_SHORTFALL = Decimal("0.01")
# The wording of the protocol, pinned by a test.
RULES = {
    1: "Return: CAGR >= benchmark - 1.0 percentage points, full and OOS.",
    2: "Drawdown: full <= 0.75 x benchmark's; OOS strictly below it.",
    3: "Sharpe: strictly above the benchmark's, unrounded, full and OOS.",
    4: "Stability: grids trend 150/180/200/220/250; momentum lookback 63/126/189/252 x top_n 3/4. "
    "At least 75% of points meet 1-3, and the full-window CAGR range is <= 3.0 percentage points.",
    5: "Walk-forward (5 years / 1 year, same grids): annualised chained return >= benchmark - 1.0 "
    "percentage points.",
    6: "Stress costs: 1-3 hold.",
    7: "No rule 3 or 4 trip in full or OOS, and all ledger checks clean.",
}
LEDGER_CHECK = (
    "ledger checks clean (run_checked raises on a failed check, which aborts the gate, so a run "
    "that has numbers is clean)"
)
# Any inexact result raises instead of being rounded.
_EXACT = Context(prec=1000, traps=[Inexact])


@dataclass(frozen=True)
class RunStats:
    """One run over one window, of a trader or the benchmark."""

    cagr: Decimal | None
    max_drawdown: Decimal | None
    sharpe: Decimal | None
    trips: tuple[str, ...] = ()  # rule 3 and 4


@dataclass(frozen=True)
class Versus:
    trader: RunStats
    benchmark: RunStats  # same window, cash and costs


@dataclass(frozen=True)
class Windows:
    full: Versus
    oos: Versus


@dataclass(frozen=True)
class Evidence:
    """All numbers of one trader at one cash level, under enforced or monitor limits."""

    name: str
    cash: Decimal
    base: Windows
    ledger_clean: bool
    grid: tuple[tuple[str, Windows], ...] = ()  # label and runs of every grid point
    expected_grid: tuple[str, ...] = ()  # the labels `grid` must have, each once
    base_label: str = ""  # must be one of them
    walk_forward: tuple[Decimal | None, Decimal | None] | None = None  # trader, benchmark
    stress: Windows | None = None
    shortfalls: Mapping[str, Decimal | None] = field(default_factory=dict)  # of every run
    # Trips of the runs criterion 7 does not cover (grid, stress, walk-forward), by run.
    other_trips: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def status(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


@dataclass(frozen=True)
class Check:
    what: str
    value: Decimal | None
    benchmark: Decimal | None  # None where the rule has no benchmark
    limit: Decimal | None
    passed: bool
    note: str = ""


@dataclass(frozen=True)
class Criterion:
    number: int
    rule: str
    checks: tuple[Check, ...]  # empty: not run

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    @property
    def status(self) -> str:
        return status(self.passed) if self.checks else "not run"


@dataclass(frozen=True)
class Judgement:
    criteria: tuple[Criterion, ...]

    @property
    def met(self) -> bool:
        return all(c.passed for c in self.criteria)


@dataclass(frozen=True)
class LevelVerdict:
    cash: Decimal
    enforced: Judgement
    monitor: Judgement
    passed: bool  # enforced criteria met here and at every level from here to the headline
    flags: tuple[str, ...]  # for decision-maker; never change `passed`
    other_trips: Mapping[str, tuple[str, ...]]  # enforced, outside criterion 7


@dataclass(frozen=True)
class Verdict:
    name: str
    eligible: bool
    passed: bool  # at the headline level
    levels: tuple[LevelVerdict, ...]  # by cash


def _defined(x: Decimal | None) -> TypeGuard[Decimal]:
    return x is not None and x.is_finite()


def _at_least(what: str, value: Decimal | None, bench: Decimal | None) -> Check:
    """value >= benchmark - 1.0 percentage points."""
    if not (_defined(value) and _defined(bench)):
        return Check(what, value, bench, None, False, "undefined")
    with localcontext(_EXACT):
        limit = bench - RETURN_MARGIN
    return Check(what, value, bench, limit, value >= limit)


def _drawdown(what: str, v: Versus, factor: Decimal | None) -> Check:
    """value <= factor x benchmark; without a factor strictly below the benchmark."""
    value, bench = v.trader.max_drawdown, v.benchmark.max_drawdown
    if not (_defined(value) and _defined(bench)):
        return Check(what, value, bench, None, False, "undefined")
    if factor is None:
        return Check(what, value, bench, bench, value < bench)
    with localcontext(_EXACT):
        limit = factor * bench
    return Check(what, value, bench, limit, value <= limit)


def _sharpe(what: str, v: Versus) -> Check:
    value, bench = v.trader.sharpe, v.benchmark.sharpe
    if not (_defined(value) and _defined(bench)):
        return Check(what, value, bench, None, False, "undefined")
    return Check(what, value, bench, bench, value > bench)


def _one_to_three(w: Windows) -> tuple[tuple[Check, ...], ...]:
    f, o = w.full, w.oos
    return (
        (
            _at_least("full CAGR", f.trader.cagr, f.benchmark.cagr),
            _at_least("OOS CAGR", o.trader.cagr, o.benchmark.cagr),
        ),
        (
            _drawdown("full max drawdown", f, DRAWDOWN_FACTOR),
            _drawdown("OOS max drawdown", o, None),
        ),
        (_sharpe("full Sharpe", f), _sharpe("OOS Sharpe", o)),
    )


def _stability(e: Evidence) -> tuple[Check, ...]:
    grid, n = e.grid, len(e.grid)
    labels = [label for label, _ in grid]
    complete = (
        sorted(labels) == sorted(e.expected_grid)
        and len(set(labels)) == n
        and e.base_label in labels
    )
    good = sum(all(c.passed for cs in _one_to_three(w) for c in cs) for _, w in grid)
    with localcontext(_EXACT):
        enough = n > 0 and good >= GRID_SHARE * n
    cagrs = [x for _, w in grid if _defined(x := w.full.trader.cagr)]
    spread = None
    if cagrs and len(cagrs) == n:
        with localcontext(_EXACT):
            spread = max(cagrs) - min(cagrs)
    return (
        Check(
            "grid points that meet 1-3", Decimal(good), None, GRID_SHARE * n, enough, f"of {n}"
        ),
        Check(
            "full-window CAGR range", spread, None, MAX_CAGR_RANGE,
            spread is not None and spread <= MAX_CAGR_RANGE,
            "undefined" if spread is None else "",
        ),
        Check("every grid point once, with the base params", None, None, None, complete),
    )  # fmt: skip


def _clean(e: Evidence) -> tuple[Check, ...]:
    trips = {"full": e.base.full.trader.trips, "OOS": e.base.oos.trader.trips}
    return (
        *(
            Check(f"{w} trips", Decimal(len(t)), None, Decimal(0), not t, "; ".join(t))
            for w, t in trips.items()
        ),
        Check(LEDGER_CHECK, None, None, None, e.ledger_clean),
    )


def judge(e: Evidence) -> Judgement:
    """Without evidence for criterion 4, 5 or 6 a candidate fails it; for others it is not run."""
    missing = (Check("evidence", None, None, None, False, "missing"),)
    none = missing if e.name in CANDIDATES else ()
    checks = (
        *_one_to_three(e.base),
        _stability(e) if e.grid else none,
        (_at_least("annualised chained return", *e.walk_forward),) if e.walk_forward else none,
        tuple(c for cs in _one_to_three(e.stress) for c in cs) if e.stress else none,
        _clean(e),
    )
    return Judgement(tuple(Criterion(n, RULES[n], cs) for n, cs in enumerate(checks, 1)))


def _flags(e: Evidence, enforced: Judgement, monitor: Judgement) -> tuple[str, ...]:
    pairs = zip(enforced.criteria, monitor.criteria, strict=True)
    differ = [str(a.number) for a, b in pairs if a.passed != b.passed]
    out = []
    if differ:
        out.append(f"monitor verdict differs from enforced: criteria {', '.join(differ)}")
    over = [
        (not x.is_finite(), x if x.is_finite() else MAX_SHORTFALL, run)
        for run, x in e.shortfalls.items()
        if x is not None and not (x.is_finite() and x <= MAX_SHORTFALL)
    ]
    if over:
        *_, worst = max(over, key=lambda o: o[:2])
        out.append(
            f"funding shortfall above 1% in {len(over)} of {len(e.shortfalls)} runs, "
            f"worst {e.shortfalls[worst]}: {worst}"
        )
    if tripped := [run for run, trips in e.other_trips.items() if trips]:
        runs = "; ".join(tripped)
        out.append(f"rule 3 or 4 trips outside criterion 7 in {len(tripped)} runs: {runs}")
    return tuple(out)


def verdict(
    name: str,
    enforced: Mapping[Decimal, Evidence],
    monitor: Mapping[Decimal, Evidence],
    *,
    headline: Decimal,
) -> Verdict:
    """A pass needs the headline level and covers only levels contiguous with it."""
    cash = sorted(enforced)
    if headline not in enforced:
        raise ValueError(f"{name}: no evidence at the headline cash level {headline}")
    if set(monitor) != set(enforced):
        raise ValueError(f"{name}: enforced and monitor cash levels differ")
    for side in (enforced, monitor):
        if any((e.name, e.cash) != (name, c) for c, e in side.items()):
            raise ValueError(f"{name}: evidence of another trader or cash level")
    eligible = name in CANDIDATES
    judged = {c: (judge(enforced[c]), judge(monitor[c])) for c in cash}
    passing: set[Decimal] = set()
    at = cash.index(headline)
    for way in (cash[at::-1], cash[at:]):
        for c in way:
            if not (eligible and judged[c][0].met):
                break
            passing.add(c)
    levels = tuple(
        LevelVerdict(
            c,
            *judged[c],
            c in passing,
            _flags(enforced[c], *judged[c]),
            {run: t for run, t in enforced[c].other_trips.items() if t},
        )
        for c in cash
    )
    return Verdict(name, eligible, headline in passing, levels)
