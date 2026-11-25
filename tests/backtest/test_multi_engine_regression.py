"""Constant shares give exactly the results stored before dated allocations (T3.6f).

A one-off guard: the digests were made at commit 22c24a3, from `repr` of the behavioural result
fields and the postings (not of the reports, which get new columns). They also change when a class
of those results gets a field. Regenerate them, by printing `digest(simulate(seed))` per seed, only
for such a change of shape or a decided change of constant-share behaviour, and name the decision
in the commit; otherwise a difference is a bug. Delete the guard when it has no more use.
"""

from decimal import Decimal as D
from hashlib import sha256

import pytest
from ledger_helpers import IDS, golden, golden_cross
from test_multi_engine_random import SEEDS, simulate

from tradingbot.backtest.multi_ledger import record_run
from tradingbot.backtest.multi_report import report_run
from tradingbot.backtest.multi_types import MultiResult

FIELDS = ("run_id", "equity_curve", "trader_equity", "start_unallocated_sek", "fills",
          "trader_fills", "cash_events", "order_notes", "decisions", "risk_runs", "funding",
          "trips", "data_snapshot")  # fmt: skip

# First 8 hex digits per seed.
STORED = """
7e7d9bfb 5e93ebd4 b321c412 ca09c8a1 3aaeec15 eb0c652b 03412426 88933640 5cbee0e7 46410ab4
0a25e8f5 c8246695 86579b8f 2e12679e 0d7e26ea 53729237 87764078 3a5bd5c8 fd942386 52fc0fc7
97e1c675 ec878ef6 13004f48 031d65e9 885b844d ca3f42d2 cc61a8c8 4916d5e3 7664f1da 7f57957b
5dfbd67c 9fd92d28 b60db7bb 0d98483e a3d2de32 773c3b46
""".split()  # noqa: SIM905
STORED_GOLDEN = "b06cdea2fd6571d5"


def digest(result: MultiResult) -> str:
    values = [getattr(result, name) for name in FIELDS]
    return sha256(repr([*values, record_run(result, IDS)]).encode()).hexdigest()[:8]


@pytest.mark.parametrize("seed", SEEDS)
def test_random_runs_are_unchanged(seed: int) -> None:
    result = simulate(seed)
    assert digest(result) == STORED[seed]
    assert not result.transfers and not result.dues


def test_golden_runs_are_unchanged() -> None:
    assert digest(golden()) + digest(golden_cross()) == STORED_GOLDEN


def test_golden_report_values_are_unchanged() -> None:
    report = report_run(golden())
    a, b, system = report.traders["a"].metrics, report.traders["b"].metrics, report.system
    assert a is not None and b is not None
    assert [str(m.total_return) for m in (a, b)] == ["0.08772", "0.036557"]
    assert str(system.total_return) == "0.0548270945172905482709451729054827094517290548271"
    assert str(a.sharpe) == "7.8892346352551144910058617461024380120791387387051"
    assert str(b.max_drawdown) == "0.0016666666666666666666666666666666666666666666666667"
    assert str(b.cagr) == "78.153612363320710613554481698251662129877079967886"
    assert str(b.cost_share) == "0.064208676064029489061060104440424587869893170415373"
    assert str(b.turnover) == "61.650783153116230084273061946357814444691330896089"
    assert [str(m.profit_factor) for m in (a, b)] == ["220.3", "22.9342"]
    assert (a.end_value, b.end_value, b.total_costs_sek) == (
        D("54386.00"), D("31096.71"), D("75.25"),
    )  # fmt: skip


def test_random_report_values_are_unchanged() -> None:
    first, last = report_run(simulate(0)), report_run(simulate(30))
    assert str(first.system.sharpe) == "-0.41423100092524974976764289177646232034868387260391"
    assert str(last.system.total_return) == "0.0645188661280195326327729258740174266135521529857"
    m = first.traders["t1"].metrics
    assert m is not None
    assert str(m.max_drawdown) == "0.10142733987734869413585689374791825858657105350810"
    assert str(m.cost_share) == "18.667808219178082191780821917808219178082191780822"
    for r in (*first.traders.values(), *last.traders.values()):
        assert (r.has_flows, r.low_capital_sessions) == (False, 0)
