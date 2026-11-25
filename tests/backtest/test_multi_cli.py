"""multi-backtest CLI: wiring of the two runs, errors, storing and the report."""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from run_helpers import BENCH, synthetic_inputs
from sqlalchemy import Engine, distinct, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.backtest import multi_run
from tradingbot.backtest.costs import load_cost_config
from tradingbot.backtest.multi_html import render_multi_report
from tradingbot.backtest.multi_ledger import check_broker_id_length, record_run
from tradingbot.backtest.multi_run import (
    MultiBacktest,
    monitor_config,
    run_multi,
)
from tradingbot.backtest.multi_store import StoreError
from tradingbot.backtest.multi_types import FundedBuys
from tradingbot.backtest.run import run_benchmark
from tradingbot.data.tables import InstrumentRow
from tradingbot.data.universe import UniverseEntry
from tradingbot.ledger.tables import AccountRow, EventRow, JournalEntryRow, SnapshotRow
from tradingbot.risk import RiskAction, RiskRule
from tradingbot.risk.config import load_risk_config
from tradingbot.risk.tables import RiskRunRow
from tradingbot.traders.config import load_traders

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]
COSTS = ROOT / "config" / "costs.yaml"
RISK = ROOT / "config" / "risk.yaml"
START = date(2011, 6, 1)
TABLES = (EventRow, JournalEntryRow, AccountRow, SnapshotRow, RiskRunRow)

# Test-only example; the repository's config/traders.yaml stays a stub.
TRADERS = """
traders:
  - id: t-a
    strategy: momentum
    params: {lookback: 20, skip: 0, top_n: 1}
    universe: [AAA, BBB]
    schedule: weekly
    budget_share: 0.5
    approval: auto
    account: acct
    enabled: true
  - id: t-b
    strategy: buy_and_hold
    params: {weights: {AAA: 0.5, BBB: 0.5}}
    universe: [AAA, BBB]
    schedule: monthly
    budget_share: 0.3
    approval: auto
    account: acct
    enabled: true
  - id: t-off
    strategy: momentum
    universe: [AAA]
    schedule: weekly
    budget_share: 0.1
    approval: auto
    account: acct
    enabled: false
"""

# t-a goes from 0.5 to 0.2 of the capital and t-b from 0.3 to 0.6.
DATED = TRADERS.replace(
    "budget_share: 0.5",
    "allocations: [{from: 2011-01-01, budget_share: 0.5}, {from: 2011-09-01, budget_share: 0.2}]",
).replace(
    "budget_share: 0.3",
    "allocations: [{from: 2011-01-01, budget_share: 0.3}, {from: 2011-09-01, budget_share: 0.6}]",
)


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def begin(self) -> "_FakeSession":
        raise AssertionError("nothing may be written without --store")


@pytest.fixture(autouse=True)
def fake_data(monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = synthetic_inputs()
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    monkeypatch.setattr(cli, "_session_factory", lambda: _FakeSession)
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    monkeypatch.setattr(cli, "load_inputs", lambda session, e, end, supplemental=(): inputs)


def write(tmp_path: Path, text: str = TRADERS, name: str = "traders.yaml") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def tripping_risk(tmp_path: Path) -> Path:
    """A 2 % trader drawdown limit: the enforced run trips, the monitor run cannot."""
    text = RISK.read_text(encoding="utf-8").replace(
        "trader_max_drawdown: 0.20", "trader_max_drawdown: 0.02"
    )
    return write(tmp_path, text, "tight-risk.yaml")


def invoke(
    tmp_path: Path,
    *args: str,
    traders: Path | None = None,
    risk: Path = RISK,
    costs: Path = COSTS,
    out: Path | None = None,
) -> tuple[int, str, Path]:
    out = out or tmp_path / "r.html"
    argv = [
        "multi-backtest",
        *("--out", str(out), "--costs", str(costs), "--risk", str(risk)),
        *("--traders", str(traders or write(tmp_path))),
        *args,
    ]
    res = runner.invoke(cli.app, argv)
    # typer colours its own errors on GitHub Actions, which splits option names
    return res.exit_code, re.sub(r"\x1b\[[0-9;]*m", "", res.output), out


def direct(
    tmp_path: Path, risk: Path = RISK, ids: dict[str, int] | None = None, text: str = TRADERS
) -> MultiBacktest:
    inputs = synthetic_inputs()
    configs = load_traders(write(tmp_path, text), ["AAA", "BBB", "BCH"]).traders
    return run_multi(
        inputs, configs, load_risk_config(risk), benchmark_symbol="BCH", run_id="db1",
        start=START, end=inputs.last_price_day, cash=D(100000),
        cost_config=load_cost_config(COSTS), instrument_ids=ids,
    )  # fmt: skip


def inputs_days() -> list[date]:
    inputs = synthetic_inputs()
    return [d for d in inputs.sessions if START <= d <= inputs.last_price_day]


def cells(html: str, heading: str) -> list[list[str]]:
    """Table rows of the section after `<h2>heading`."""
    section = html.split(f"<h2>{heading}", 1)[1].split("<h2>", 1)[0]
    return [re.findall(r"<t[dh]>(.*?)</t[dh]>", r) for r in re.findall(r"<tr>(.*?)</tr>", section)]


def test_happy_path_report(tmp_path: Path) -> None:
    code, output, out = invoke(tmp_path, "--start", "2011-06-01", "--run-id", "r1")
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    for needle in ("t-a", "t-b", "system", "benchmark (BCH)", "Diagnostic: monitor run",
                   "Reconciliation", "Funding shortfall", "Assumptions", "<svg"):  # fmt: skip
        assert needle in html
    assert "t-off" not in html
    for run in ("enforced", "monitor"):
        for row in ("trader t-a", "trader t-b", "system", "benchmark (BCH)"):
            assert f"{run} {row}: CAGR" in output
    assert "Sharpe" in output


def test_report_shows_unallocated_files_and_benchmark(tmp_path: Path) -> None:
    _, _, out = invoke(tmp_path, "--start", "2011-06-01")
    html = out.read_text(encoding="utf-8")
    rows = {r[0]: r for r in cells(html, "Traders")}
    assert rows["unallocated"][-2:] == ["20.00%", "20,000.00"]
    assert rows["t-a"][-2:] == ["50.00%", "50,000.00"]
    assert rows["t-b"][-1] == "30,000.00"
    top = html.split("<h2>", 1)[0]
    files = {k: v for k, v in re.findall(r"<tr><th>(.*?)</th><td>(.*?)</td></tr>", top)}
    assert files["Traders file"] == "traders.yaml"
    assert (files["Risk file"], files["Cost config file"]) == ("risk.yaml", "costs.yaml")
    assert files["Universe file"] == "universe.yaml"
    assert files["Benchmark"].startswith("BCH, schedule once")
    assert "idle unallocated cash" in html
    assert "system" in html.split("<h2>Equity")[1]


def test_report_of_a_share_change(tmp_path: Path) -> None:
    code, output, out = invoke(tmp_path, "--start", "2011-06-01", traders=write(tmp_path, DATED))
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    rows = {r[0]: r for r in cells(html, "Traders")}
    assert rows["t-a"][5] == "50.00%, 20.00% from 2011-09-01"
    assert rows["t-b"][5:] == ["30.00%, 60.00% from 2011-09-01", "30,000.00"]
    table = cells(html, "Trips, funding")
    moved = table[table.index(["Session", "Transfer of", "SEK"]) + 1 :]
    assert moved[0][:2] == ["2011-09-01", "t-b"]  # from the 20 % unallocated
    assert moved[1][1] == "t-a" and moved[1][2].startswith("-") and moved[1][0] > "2011-09-01"
    assert [r[0] for r in moved[-2:]] == ["t-a", "t-b"]
    assert [
        "t-a",
        "2011-06-01",
        str(len(inputs_days())),
        "0",
        "flow-affected, same window",
    ] in table
    unpaid = sum(r[1] != "0.00" for r in moved[-2:])
    assert f"Releasing traders with something still due: {unpaid}" in html
    assert moved[-3] == ["Share changed", "Still owes (SEK)", "Still to receive (SEK)"]
    # without a change there is no such table
    code, _, out = invoke(tmp_path, "--start", "2011-06-01")
    html = out.read_text(encoding="utf-8")
    assert "Share changed" not in html and "Releasing traders" not in html
    assert ["t-a", "2011-06-01", str(len(inputs_days())), "0", "same window, no flows"] in cells(
        html, "Trips, funding"
    )


def test_a_late_trader_is_not_comparable(tmp_path: Path) -> None:
    late = TRADERS.replace(
        "budget_share: 0.3", "allocations: [{from: 2011-09-01, budget_share: 0.3}]"
    )
    code, output, out = invoke(tmp_path, "--start", "2011-06-01", traders=write(tmp_path, late))
    assert code == 0, output
    n = len([d for d in inputs_days() if d >= date(2011, 9, 1)])
    row = ["t-b", "2011-09-01", str(n), "0", "not comparable: other window"]
    assert row in cells(out.read_text(encoding="utf-8"), "Trips, funding")


def test_shares_above_1_are_a_config_error(tmp_path: Path) -> None:
    configs = load_traders(write(tmp_path), ["AAA", "BBB", "BCH"]).traders
    extra = [c.model_copy(update={"budget_share": D("0.6")}) for c in configs]
    inputs = synthetic_inputs()
    with pytest.raises(
        multi_run.MultiConfigError, match=r"^db1: shares .* at the start: 1.2 \(t-a"
    ):
        run_multi(
            inputs, extra, load_risk_config(RISK), benchmark_symbol="BCH", run_id="db1",
            start=START, end=inputs.last_price_day, cash=D(100000),
            cost_config=load_cost_config(COSTS),
        )  # fmt: skip


def test_report_is_deterministic(tmp_path: Path) -> None:
    _, _, out = invoke(tmp_path, "--start", "2011-06-01")
    first = out.read_text(encoding="utf-8")
    out.unlink()
    invoke(tmp_path, "--start", "2011-06-01")
    assert out.read_text(encoding="utf-8") == first


def test_monitor_differs_only_in_drawdown_limits() -> None:
    risk = load_risk_config(RISK)
    mon = monitor_config(risk)
    assert mon.trader_max_drawdown == mon.system_max_drawdown == 1
    changed = {k for k in type(risk).model_fields if getattr(risk, k) != getattr(mon, k)}
    assert changed == {"trader_max_drawdown", "system_max_drawdown"}


def test_enforced_trips_monitor_does_not_other_inputs_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    real = multi_run.run_multi_backtest

    def spy(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(multi_run, "run_multi_backtest", spy)
    risk = tripping_risk(tmp_path)
    bt = direct(tmp_path, risk)
    assert any(r.disabled_on for r in bt.enforced.report.traders.values())
    assert not any(r.disabled_on for r in bt.monitor.report.traders.values())
    assert bt.monitor.report.system_tripped_on is None
    enforced, monitor = calls
    assert enforced["risk_config"] == load_risk_config(risk)
    assert monitor["risk_config"] == monitor_config(load_risk_config(risk))
    same = set(enforced) - {"risk_config", "traders"}
    assert all(enforced[k] == monitor[k] for k in same)
    assert [t.trader_id for t in enforced["traders"]] == [t.trader_id for t in monitor["traders"]]


def test_benchmark_is_the_same_window_cash_and_costs(tmp_path: Path) -> None:
    inputs = synthetic_inputs()
    bt = direct(tmp_path)
    expected = run_benchmark(
        inputs, "BCH", start=START, end=inputs.last_price_day, cash=D(100000),
        cost_config=load_cost_config(COSTS),
    )  # fmt: skip
    assert bt.benchmark == expected


def test_headline_is_the_enforced_run(tmp_path: Path) -> None:
    bt = direct(tmp_path, tripping_risk(tmp_path))
    enforced, monitor = bt.enforced.report.system, bt.monitor.report.system
    assert enforced.end_value != monitor.end_value
    html = render_multi_report(bt, run_id="db1", files={})
    head = cells(html, "Metrics (enforced")
    end_row = next(r for r in head if r[0] == "End value (SEK)")
    names = head[0][1:]
    assert end_row[1 + names.index("system")] == f"{enforced.end_value:,.2f}"
    diag = next(r for r in cells(html, "Diagnostic") if r[0] == "End value (SEK)")
    assert diag[1 + names.index("system")] == f"{monitor.end_value:,.2f}"


def test_headline_chart_is_drawn_from_the_enforced_curve(tmp_path: Path) -> None:
    bt = direct(tmp_path, tripping_risk(tmp_path))

    def system_line(b: MultiBacktest) -> str:
        html = render_multi_report(b, run_id="x", files={})
        found = re.search(r'points="([^"]*)"><title>system</title>', html)
        assert found
        return found.group(1)

    headline = system_line(bt)
    assert headline == system_line(replace(bt, monitor=bt.enforced))  # the monitor is not drawn
    assert headline != system_line(replace(bt, enforced=bt.monitor))


def test_table_cells_equal_report_values(tmp_path: Path) -> None:
    bt = direct(tmp_path)
    report = bt.enforced.report
    traders = dict(report.traders)
    traders["t-a"] = replace(
        traders["t-a"], funding=FundedBuys(D(1000), D(400)), shortfall_share=D("0.6"),
        reduced_buys=3, skipped_buys=5, dropped_after_split_sells=7, disabled_on=date(2011, 7, 1),
    )  # fmt: skip
    decisions = {(RiskRule.SYMBOL_CAP, RiskAction.TRIMMED): 2,
                 (RiskRule.ORDER_SIZE, RiskAction.REJECTED): 4}  # fmt: skip
    new = replace(report, traders=traders, risk_decisions=decisions)
    html = render_multi_report(
        replace(bt, enforced=replace(bt.enforced, report=new)), run_id="x", files={}
    )
    details = {r[0]: r for r in reversed(cells(html, "Trips, funding"))}  # the first table
    assert details["t-a"] == ["t-a", "2011-07-01", "1,000.00", "400.00", "60.00%", "3", "5", "7"]
    assert cells(html, "Risk decisions (enforced)")[1:] == [
        ["5 SYMBOL_CAP", "TRIMMED", "2"],
        ["8 ORDER_SIZE", "REJECTED", "4"],
    ]


def test_default_run_id_fits_broker_ids() -> None:
    check_broker_id_length("mb" + "0" * 8, ["x" * 16], ["XACT-SVERIGE"])


def id_of(tmp_path: Path, *args: str, text: str = TRADERS, **kw: Any) -> str:
    code, output, out = invoke(tmp_path, "--start", "2011-06-01", *args,
                               traders=write(tmp_path, text), **kw)  # fmt: skip
    assert code == 0, output
    found = re.search(r"Run id</th><td>(mb[0-9a-f]{8}) ", out.read_text(encoding="utf-8"))
    assert found
    return found.group(1)


def test_default_run_id_follows_each_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = id_of(tmp_path)
    text = COSTS.read_text().replace(
        "XLON: {currency: GBP, rate: 0.0005", "XLON: {currency: GBP, rate: 0.0006"
    )
    costs = write(tmp_path, text, "c.yaml")
    assert costs.read_text() != COSTS.read_text()
    changed = {
        "start": id_of(tmp_path, "--start", "2011-06-02"),
        "end": id_of(tmp_path, "--end", "2012-03-29"),
        "cash": id_of(tmp_path, "--cash", "200000"),
        "traders": id_of(tmp_path, text=TRADERS.replace("budget_share: 0.5", "budget_share: 0.4")),
        "share change": id_of(tmp_path, text=DATED),
        "its date": id_of(tmp_path, text=DATED.replace("2011-09-01", "2011-09-02")),
        "its share": id_of(tmp_path, text=DATED.replace("0.2}", "0.25}")),
        "risk": id_of(tmp_path, risk=tripping_risk(tmp_path)),
        "costs": id_of(tmp_path, costs=costs),
    }
    same = {
        "cash 100000.00": id_of(tmp_path, "--cash", "100000.00"),
        "comments": id_of(tmp_path, text="# a comment\n" + TRADERS),
        "disabled trader": id_of(
            tmp_path, text=TRADERS.replace("budget_share: 0.1", "budget_share: 0.05")
        ),
    }
    assert set(same.values()) == {base}, same
    entries = [
        UniverseEntry(i, i.symbol, None, i.symbol == "AAA") for i in synthetic_inputs().instruments
    ]
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    changed["benchmark"] = id_of(tmp_path)
    other = replace(synthetic_inputs(), data_snapshot="2012-03-30:bars=test:other")
    monkeypatch.setattr(cli, "load_inputs", lambda session, e, end, supplemental=(): other)
    changed["snapshot"] = id_of(tmp_path)
    assert len({base, *changed.values()}) == 12, changed


def test_long_default_id_hint(tmp_path: Path) -> None:
    long_trader = TRADERS.replace("id: t-a", "id: " + "a" * 30)
    code, output, _ = invoke(tmp_path, traders=write(tmp_path, long_trader))
    assert code == 2
    assert "pass a shorter --run-id or shorten the trader ids" in output
    code, output, _ = invoke(tmp_path, "--run-id", "x" * 80)
    assert "shorter --run-id" not in output


@pytest.mark.parametrize(
    ("text", "args", "code", "message"),
    [
        ("traders: [", [], 2, "invalid YAML"),
        (TRADERS.replace("enabled: true", "enabled: false"), [], 2, "no enabled traders"),
        (TRADERS.replace("[AAA, BBB]", "[AAA, ZZZ]", 1), [], 2, "unknown symbols"),
        (TRADERS, ["--run-id", "x" * 80], 2, "needs broker ids of"),
        (TRADERS, ["--cash", "0"], 2, "--cash"),
        (TRADERS, ["--cash", "10.001"], 2, "--cash"),
        (TRADERS, ["--cash", "Infinity"], 2, "--cash"),
        (TRADERS, ["--cash", "NaN"], 2, "--cash"),
        (TRADERS, ["--start", "2012-01-01", "--end", "2011-01-01"], 2, "--start"),
        (TRADERS, ["--start", "2030-01-01", "--end", "2030-02-01"], 1, "no trading sessions"),
    ],
)
def test_errors(tmp_path: Path, text: str, args: list[str], code: int, message: str) -> None:
    got, output, out = invoke(tmp_path, *args, traders=write(tmp_path, text))
    assert got == code
    assert "error" in output.lower()
    assert message in output
    assert not out.exists()


def test_missing_traders_file(tmp_path: Path) -> None:
    code, output, _ = invoke(tmp_path, traders=tmp_path / "none.yaml")
    assert code == 2
    assert "file not found" in output


def test_arithmetic_error_is_a_run_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**kwargs: object) -> None:
        raise ArithmeticError("overflow")

    monkeypatch.setattr(multi_run, "run_multi_backtest", boom)
    code, output, out = invoke(tmp_path, "--start", "2011-06-01")
    assert code == 1
    assert "overflow" in output
    assert not out.exists()


def test_long_run_id_fails_before_simulating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**kwargs: object) -> None:
        raise AssertionError("simulated")

    monkeypatch.setattr(multi_run, "run_multi_backtest", boom)
    code, output, _ = invoke(tmp_path, "--run-id", "x" * 80)
    assert code == 2
    assert "needs broker ids of" in output


def fail_on_call(monkeypatch: pytest.MonkeyPatch, name: str, n: int) -> None:
    real: Callable[..., Any] = getattr(multi_run, name)
    count = [0]

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        count[0] += 1
        if count[0] == n:
            raise RuntimeError(f"boom in {name}")
        return real(*args, **kwargs)

    monkeypatch.setattr(multi_run, name, wrapper)


@pytest.mark.parametrize("name", ["reconcile_run", "decompose_run"])
@pytest.mark.parametrize("n", [1, 2])  # the enforced run, then the monitor run
def test_failed_check_in_either_run_writes_no_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, n: int
) -> None:
    fail_on_call(monkeypatch, name, n)
    code, output, out = invoke(tmp_path, "--start", "2011-06-01")
    assert (code, f"boom in {name}" in output, out.exists()) == (1, True, False)


# DB tests


def use_db(ledger: Engine, monkeypatch: pytest.MonkeyPatch, instruments: bool = True) -> None:
    factory = sessionmaker(ledger)
    monkeypatch.setattr(cli, "_session_factory", lambda: factory)
    if instruments:
        with Session(ledger) as s, s.begin():
            s.add_all(
                InstrumentRow(symbol=i.symbol, isin=f"XX000000000{n}", exchange=i.exchange,
                              currency=i.currency)
                for n, i in enumerate(synthetic_inputs().instruments)
            )  # fmt: skip


def stored(ledger: Engine) -> tuple[int, ...]:
    with Session(ledger) as s:
        return tuple(s.scalar(select(func.count()).select_from(t)) or 0 for t in TABLES)


def scenarios(ledger: Engine) -> set[str]:
    with Session(ledger) as s:
        return {x for t in TABLES for x in s.scalars(select(distinct(t.scenario)))}


@pytest.mark.db
def test_store_is_opt_in_and_stores_only_the_enforced_run(
    tmp_path: Path, ledger: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_db(ledger, monkeypatch)
    risk = tripping_risk(tmp_path)  # the two runs differ
    args = ("--start", "2011-06-01", "--run-id", "db1")
    code, output, _ = invoke(tmp_path, *args, risk=risk)
    assert code == 0, output
    assert stored(ledger) == (0,) * 5
    code, output, _ = invoke(tmp_path, *args, "--store", risk=risk)
    assert code == 0, output
    assert scenarios(ledger) == {"backtest:db1"}
    with Session(ledger) as s:
        ids = {r.symbol: r.id for r in s.execute(select(InstrumentRow.id, InstrumentRow.symbol))}
    bt = direct(tmp_path, risk, ids)
    mon = record_run(bt.monitor.result, ids)
    enf = record_run(bt.enforced.result, ids)
    assert len(mon) != len(enf) or bt.monitor.result.risk_runs != bt.enforced.result.risk_runs
    done = stored(ledger)
    assert done[0] == len(enf)
    assert done[4] == len(bt.enforced.result.risk_runs)
    assert done[3] > 0


@pytest.mark.db
def test_duplicate_store_fails_before_simulating(
    tmp_path: Path, ledger: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_db(ledger, monkeypatch)
    args = ("--start", "2011-06-01", "--run-id", "db1", "--store")
    assert invoke(tmp_path, *args)[0] == 0
    done = stored(ledger)

    def boom(**kwargs: object) -> None:
        raise AssertionError("simulated")

    monkeypatch.setattr(multi_run, "run_multi_backtest", boom)
    code, output, _ = invoke(tmp_path, *args)
    assert code == 1
    assert "already stored" in output
    assert stored(ledger) == done


@pytest.mark.db
def test_missing_instruments_fail_with_exit_1(
    tmp_path: Path, ledger: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_db(ledger, monkeypatch, instruments=False)
    code, output, out = invoke(tmp_path, "--start", "2011-06-01", "--store")
    assert code == 1
    assert "instruments not stored: AAA, BBB" in output
    assert not out.exists()
    assert stored(ledger) == (0,) * 5


@pytest.mark.db
def test_failed_store_leaves_nothing_behind(
    tmp_path: Path, ledger: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_db(ledger, monkeypatch)
    real = cli.store_run

    def store_then_fail(*args: Any) -> str:
        real(*args)
        raise StoreError("late failure") from ValueError("x")

    monkeypatch.setattr(cli, "store_run", store_then_fail)
    code, output, out = invoke(tmp_path, "--start", "2011-06-01", "--store")
    assert code == 1
    assert "late failure (ValueError)" in output
    assert not out.exists()
    assert stored(ledger) == (0,) * 5


@pytest.mark.db
@pytest.mark.parametrize("name", ["reconcile_run", "decompose_run"])
@pytest.mark.parametrize("n", [1, 2])
def test_failed_check_with_store_writes_nothing(
    tmp_path: Path, ledger: Engine, monkeypatch: pytest.MonkeyPatch, name: str, n: int
) -> None:
    use_db(ledger, monkeypatch)
    fail_on_call(monkeypatch, name, n)
    code, _, out = invoke(tmp_path, "--start", "2011-06-01", "--store")
    assert (code, out.exists(), stored(ledger)) == (1, False, (0,) * 5)


@pytest.mark.db
def test_report_write_failure_after_commit_says_so(
    tmp_path: Path, ledger: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_db(ledger, monkeypatch)
    code, output, _ = invoke(tmp_path, "--start", "2011-06-01", "--store", out=tmp_path)
    assert code == 1
    assert "was stored" in output
    assert stored(ledger)[0] > 0


@pytest.mark.db
def test_database_error_text_does_not_leak(
    tmp_path: Path,
    ledger: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    use_db(ledger, monkeypatch)

    def fail(*args: Any) -> str:
        raise OperationalError(
            "SELECT marker-statement", {"p": "marker-param"}, Exception("marker-cause")
        )

    monkeypatch.setattr(cli, "store_run", fail)
    code, output, _ = invoke(tmp_path, "--start", "2011-06-01", "--store")
    assert code == 1
    assert "OperationalError" in output
    assert "marker" not in output + caplog.text
