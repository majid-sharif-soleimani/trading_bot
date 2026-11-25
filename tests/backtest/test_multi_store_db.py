"""DB tests: a stored run passes the ledger guards and re-folds to the engine's daily state."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from unittest.mock import patch

import pytest
from engine_helpers import flat_bars
from ledger_helpers import (
    CROSS_MARKET,
    DAYS,
    GOLDEN_MARKET,
    check_rates,
    golden,
    golden_cross,
    market_of,
)
from multi_helpers import ALL
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import Session
from test_multi_engine_random import data, simulate
from test_multi_shares import dated

from tradingbot.backtest import multi_store
from tradingbot.backtest.engine import EquityPoint
from tradingbot.backtest.multi_ledger import ReconciliationError, reconcile_run, record_run
from tradingbot.backtest.multi_pnl import DayPnl, MarketData, PnlError, decompose_run
from tradingbot.backtest.multi_store import StoreError, store_run
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.data.tables import InstrumentRow
from tradingbot.ledger.tables import (
    AccountRow,
    EventRow,
    JournalEntryRow,
    JournalLineRow,
    SnapshotRow,
)
from tradingbot.ledger.writer import load_entry
from tradingbot.risk.log import load_risk_log
from tradingbot.risk.tables import RiskLogRow, RiskRunRow

pytestmark = pytest.mark.db

TABLES = (
    AccountRow,
    EventRow,
    JournalEntryRow,
    JournalLineRow,
    RiskRunRow,
    RiskLogRow,
    SnapshotRow,
)


@pytest.fixture
def ids(ledger: Engine) -> dict[str, int]:
    with Session(ledger) as s, s.begin():
        # fake unique ISINs: the test instruments share theirs
        rows = [
            InstrumentRow(symbol=i.symbol, isin=f"XX000000000{n}", exchange=i.exchange,
                          currency=i.currency)
            for n, i in enumerate(ALL)
        ]  # fmt: skip
        s.add_all(rows)
        s.flush()
        return {r.symbol: r.id for r in rows}


def counts(s: Session) -> list[int]:
    return [s.scalar(select(func.count()).select_from(t)) or 0 for t in TABLES]


# trader id (None: summed over all) -> account -> balance
State = dict[str | None, dict[str, D]]


def refold(s: Session, scenario: str, day: date) -> State:
    """Cash and shares at the close of `day`, summed by Postgres from the stored lines."""
    out: State = {None: {}}
    rows = s.execute(
        text(
            """
            SELECT a.trader_id, coalesce(i.symbol, a.currency),
                   sum(CASE WHEN a.kind = 'cash' THEN l.amount ELSE l.quantity END)
            FROM journal_lines l
            JOIN journal_entries e ON e.id = l.entry_id
            JOIN accounts a ON a.id = l.account_id
            LEFT JOIN instruments i ON i.id = a.instrument_id
            WHERE e.scenario = :scenario AND e.entry_date <= :day
              AND a.kind IN ('cash', 'position')
            GROUP BY 1, 2
            """
        ),
        {"scenario": scenario, "day": day},
    )
    for tid, account, value in rows:
        if value:
            out.setdefault(tid, {})[account] = value
            out[None][account] = out[None].get(account, D(0)) + value
    return out


def unallocated(r: MultiResult, day: date) -> D:
    flows = r.flows("unallocated").items()
    return r.start_unallocated_sek + sum(x for d, x in flows if d <= day)


def engine_state(r: MultiResult, i: int) -> State:
    points: dict[str | None, EquityPoint] = {t: p[i] for t, p in r.trader_equity.items()}
    points[None] = r.equity_curve[i]
    states = {t: {**p.cash, **p.positions} for t, p in points.items()}
    out: State = {t: {k: v for k, v in x.items() if v} for t, x in states.items()}
    free = unallocated(r, r.equity_curve[i].session)
    out["unallocated"] = {"SEK": free} if free else {}
    return {t: x for t, x in out.items() if x or t is None}


def check_snapshots(
    s: Session, result: MultiResult, scenario: str, pnl: tuple[DayPnl, ...]
) -> None:
    rows = s.scalars(
        select(SnapshotRow).where(SnapshotRow.scenario == scenario).order_by(SnapshotRow.id)
    ).all()
    assert [
        (r.snapshot_date, r.trader_id, r.nav_sek, r.cash_sek, r.positions_sek, r.net_capital_sek)
        for r in rows
    ] == [tuple(x.snapshot().values()) for x in pnl]
    navs = {(r.trader_id, r.snapshot_date): r.nav_sek for r in rows}
    points: dict[str | None, tuple[EquityPoint, ...]] = dict(result.trader_equity.items())
    points[None] = result.equity_curve
    expected = {(t, p.session): p.total_value_sek for t, ps in points.items() for p in ps}
    for p in result.equity_curve:
        expected["unallocated", p.session] = unallocated(result, p.session)
    assert navs == expected


def check_stored(
    s: Session, result: MultiResult, scenario: str, ids: dict[str, int], market: MarketData
) -> None:
    for i, point in enumerate(result.equity_curve):
        assert refold(s, scenario, point.session) == engine_state(result, i), point.session
    stored = s.scalars(
        select(JournalEntryRow.id)
        .where(JournalEntryRow.scenario == scenario)
        .order_by(JournalEntryRow.id)
    )
    drafts = [load_entry(s, i) for i in stored]
    assert drafts == [e for p in record_run(result, ids) for e in p.entries]
    reconcile_run(result, drafts, ids)
    check_snapshots(s, result, scenario, decompose_run(result, drafts, ids, market))
    assert check_rates(drafts, market.fx_rates)
    for x in result.risk_runs:
        log = load_risk_log(s.connection(), scenario=scenario, run_key=x.run_key, stage=x.stage)
        assert log is not None
        assert (log.decision_date, log.decisions) == (x.decision_date, x.decisions)
    n = s.scalar(select(func.count()).where(RiskRunRow.scenario == scenario))
    assert n == len(result.risk_runs)


def test_stored_runs_refold_every_day(ledger: Engine, ids: dict[str, int]) -> None:
    # several runs side by side; the random ones have dividends, splits, lieu and fx results
    runs = [
        (golden(), GOLDEN_MARKET),
        (replace(golden_cross(), run_id="cross"), CROSS_MARKET),
        (simulate(4), market_of(data(4))),
        (simulate(30), market_of(data(30))),
        (dated(2), market_of(data(2))),
        (dated(5), market_of(data(5))),
    ]
    for result, market in runs:
        with Session(ledger) as s, s.begin():
            assert store_run(s, result, ids, market) == f"backtest:{result.run_id}"
    with Session(ledger) as s:
        for result, market in runs:
            check_stored(s, result, f"backtest:{result.run_id}", ids, market)
            events = s.execute(
                select(EventRow.source, EventRow.broker_id)
                .where(EventRow.scenario == f"backtest:{result.run_id}")
                .order_by(EventRow.id)
            ).all()
            posted = record_run(result, ids)
            assert [tuple(e) for e in events] == [("backtest", p.event.broker_id) for p in posted]


def test_repeated_run_id_writes_nothing(ledger: Engine, ids: dict[str, int]) -> None:
    result = golden()
    with Session(ledger) as s, s.begin():
        store_run(s, result, ids, GOLDEN_MARKET)
        before = counts(s)
    assert all(before[:5])
    with Session(ledger) as s, s.begin():  # commits: the failed call itself wrote nothing
        again = pytest.raises(ValueError, match="backtest:r is already stored")
        with again:
            store_run(s, result, ids, GOLDEN_MARKET)
    with Session(ledger) as s:
        assert counts(s) == before
    with Session(ledger) as s, s.begin():  # another id is another scenario
        assert (
            store_run(s, replace(result, run_id="r2", risk_runs=()), ids, GOLDEN_MARKET)
            == "backtest:r2"
        )


def test_a_run_with_only_a_snapshot_counts_as_stored(ledger: Engine, ids: dict[str, int]) -> None:
    with Session(ledger) as s, s.begin():
        s.add(SnapshotRow(scenario="backtest:r", snapshot_date=DAYS[0], nav_sek=D(1),
                          cash_sek=D(1), positions_sek=D(0), net_capital_sek=D(1)))  # fmt: skip
    with Session(ledger) as s, s.begin(), pytest.raises(ValueError, match="already stored"):
        store_run(s, golden(), ids, GOLDEN_MARKET)


def test_a_run_with_only_a_risk_log_counts_as_stored(ledger: Engine, ids: dict[str, int]) -> None:
    result = golden()
    with Session(ledger) as s, s.begin():
        x = result.risk_runs[0]
        s.add(RiskRunRow(scenario="backtest:r", run_key=x.run_key, stage=x.stage,
                         decision_date=x.decision_date, decision_count=0))  # fmt: skip
    with Session(ledger) as s, s.begin(), pytest.raises(ValueError, match="already stored"):
        store_run(s, result, ids, GOLDEN_MARKET)


def test_nothing_is_written_when_a_later_step_fails(ledger: Engine, ids: dict[str, int]) -> None:
    result = golden()
    doubled = replace(result, risk_runs=(result.risk_runs[0],) * 2)
    failed = pytest.raises(StoreError, match=r"^backtest:r: risk run r:2024-01-02 targets failed$")
    with failed as err, Session(ledger) as s, s.begin():
        store_run(s, doubled, ids, GOLDEN_MARKET)
    assert isinstance(err.value.__cause__, IntegrityError)
    with Session(ledger) as s:
        assert not any(counts(s))


def test_snapshots_are_immutable_and_unique(ledger: Engine, ids: dict[str, int]) -> None:
    with Session(ledger) as s, s.begin():
        store_run(s, golden(), ids, GOLDEN_MARKET)
    for sql in ("UPDATE snapshots SET nav_sek = 0", "DELETE FROM snapshots", "TRUNCATE snapshots"):
        blocked = pytest.raises(DBAPIError, match="snapshots is append-only")
        with blocked, ledger.begin() as conn:
            conn.execute(text(sql))
    insert = (
        "INSERT INTO snapshots (scenario, snapshot_date, trader_id, nav_sek, cash_sek, "
        "positions_sek, net_capital_sek) VALUES (:s, '2024-01-02', :t, :nav, 1, 2, :c)"
    )
    good = {"s": "backtest:x", "t": "a", "nav": "3.01", "c": "1"}
    for bad, name in (
        ({"s": "backtest:r"}, "uq_snapshots_identity"),
        ({"s": "backtest:r", "t": None}, "uq_snapshots_identity"),  # one system row
        ({"s": "prod"}, "scenario_valid"),
        ({"t": " "}, "trader_id_not_empty"),
        ({"nav": "3.02"}, "nav_is_sum"),
        ({"nav": "NaN"}, "nav_is_sum"),
        ({"c": "NaN"}, "net_capital_is_number"),
    ):
        with pytest.raises(IntegrityError, match=name), ledger.begin() as conn:
            conn.execute(text(insert), good | bad)
    with ledger.begin() as conn:
        conn.execute(text(insert), good)


def test_a_failed_snapshot_or_wrong_market_stores_nothing(
    ledger: Engine, ids: dict[str, int]
) -> None:
    result = golden()
    wrong = replace(GOLDEN_MARKET, bars={**GOLDEN_MARKET.bars, "BBB": flat_bars(DAYS, "51")})
    with Session(ledger) as s, s.begin():
        with pytest.raises(PnlError, match=r"^r 2024-01-03 b: NAV"):
            store_run(s, result, ids, wrong)
        assert not any(counts(s))
    incomplete = patch.object(DayPnl, "snapshot", return_value={"trader_id": "a"})
    failed = pytest.raises(
        StoreError, match=r"^backtest:r: 16 snapshots 2024-01-02\.\.2024-01-05 failed$"
    )
    with incomplete, failed, Session(ledger) as s, s.begin():
        store_run(s, result, ids, GOLDEN_MARKET)
    with Session(ledger) as s:
        assert not any(counts(s))


def test_wrong_instrument_ids_are_not_written(ledger: Engine, ids: dict[str, int]) -> None:
    result = golden()
    swapped = {**ids, "AAA": ids["BBB"], "BBB": ids["AAA"]}
    with Session(ledger) as s, s.begin():
        with pytest.raises(ValueError, match=r"is not AAA but \('BBB', 'EUR'\)"):
            store_run(s, result, swapped, GOLDEN_MARKET)
        with pytest.raises(ValueError, match="instrument id -1 is not AAA but None"):
            store_run(s, result, {**ids, "AAA": -1}, GOLDEN_MARKET)
        with pytest.raises(ValueError, match=r"r: no instrument id for traded \['BBB'\]"):
            store_run(s, result, {t: i for t, i in ids.items() if t != "BBB"}, GOLDEN_MARKET)
        s.get_one(InstrumentRow, ids["AAA"]).currency = "EUR"
        s.flush()
        with pytest.raises(ValueError, match="AAA traded in SEK but is stored in EUR"):
            store_run(s, result, ids, GOLDEN_MARKET)
        assert not any(counts(s))
        s.rollback()


def test_a_failed_posting_names_the_broker_id(ledger: Engine, ids: dict[str, int]) -> None:
    result = golden()
    message = r"^backtest:r: posting r:2024-01-02:SEK:a:deposit failed$"
    for cause in (ValueError("bad"), OperationalError("", {}, Exception())):
        failing = patch.object(multi_store, "post", side_effect=cause)
        failed = pytest.raises(StoreError, match=message)
        with failing, failed as err, Session(ledger) as s, s.begin():
            store_run(s, result, ids, GOLDEN_MARKET)
        assert err.value.__cause__ is cause


def test_unreconciled_or_nested_runs_are_not_written(ledger: Engine, ids: dict[str, int]) -> None:
    result = golden()
    off = replace(result, start_unallocated_sek=D("20000.02"))
    with Session(ledger) as s, s.begin():
        with pytest.raises(ReconciliationError, match="all traders cash SEK"):
            store_run(s, off, ids, GOLDEN_MARKET)
        with pytest.raises(ValueError, match="at most 64 fit"):
            store_run(s, replace(result, run_id="x" * 56), ids, GOLDEN_MARKET)
        # a caller bug, not a failed write: not wrapped
        with s.begin_nested(), pytest.raises(RuntimeError, match="top-level") as err:
            store_run(s, result, ids, GOLDEN_MARKET)
        assert not isinstance(err.value, StoreError)
        assert not any(counts(s))
