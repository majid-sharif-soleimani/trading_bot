"""Store a multi-trader backtest in the ledger and the risk log. Not pure: writes the DB."""

from collections.abc import Mapping

from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tradingbot.backtest.multi_ledger import check_broker_id_length, reconcile_run, record_run
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.data.tables import InstrumentRow
from tradingbot.ledger.tables import AccountRow, EventRow, JournalEntryRow
from tradingbot.ledger.writer import post
from tradingbot.risk.log import write_risk_decisions
from tradingbot.risk.tables import RiskRunRow


class StoreError(RuntimeError):
    """A write failed (see the cause); the caller must roll back."""


def store_run(session: Session, result: MultiResult, instrument_ids: Mapping[str, int]) -> str:
    """Write the run under scenario `backtest:<run>` and return the scenario.

    Runs in the caller's top-level transaction; the caller commits, and rolls back on any error.
    Bad ids, a run id that was already stored and postings that do not reconcile all raise before
    anything is written. One writer per run id is assumed, as in the risk log.
    """
    check_broker_id_length(result.run_id, result.trader_equity, instrument_ids)
    scenario = f"backtest:{result.run_id}"
    for table in (EventRow, JournalEntryRow, AccountRow, RiskRunRow):
        if session.scalar(select(exists().where(table.scenario == scenario))):
            raise ValueError(f"scenario {scenario} is already stored; use a new run id")
    _check_instruments(session, result, instrument_ids)
    postings = record_run(result, instrument_ids)
    reconcile_run(result, [e for p in postings for e in p.entries], instrument_ids)
    for posting in postings:
        try:
            post(session, scenario, posting.event, posting.entries)
        except (SQLAlchemyError, ValueError) as exc:
            raise StoreError(f"{scenario}: posting {posting.event.broker_id} failed") from exc
    for run in result.risk_runs:
        try:
            write_risk_decisions(
                session.connection(),
                scenario=scenario,
                run_key=run.run_key,
                decision_date=run.decision_date,
                stage=run.stage,
                decisions=run.decisions,
            )
        except (SQLAlchemyError, ValueError) as exc:
            raise StoreError(f"{scenario}: risk run {run.run_key} {run.stage} failed") from exc
    return scenario


def _check_instruments(
    session: Session, result: MultiResult, instrument_ids: Mapping[str, int]
) -> None:
    """Every id must be the stored instrument of its symbol, in the currency it traded in."""
    traded = {(f.symbol, f.currency) for f in result.trader_fills}
    traded |= {(e.event.symbol, e.event.currency) for e in result.cash_events}
    if missing := sorted({s for s, _ in traded} - set(instrument_ids)):
        raise ValueError(f"{result.run_id}: no instrument id for traded {missing}")
    stmt = select(InstrumentRow.id, InstrumentRow.symbol, InstrumentRow.currency).where(
        InstrumentRow.id.in_(instrument_ids.values())
    )
    stored = {row.id: (row.symbol, row.currency) for row in session.execute(stmt)}
    for symbol, i in instrument_ids.items():
        if i not in stored or stored[i][0] != symbol:
            raise ValueError(f"instrument id {i} is not {symbol} but {stored.get(i)}")
    for symbol, currency in sorted(traded):
        if (found := stored[instrument_ids[symbol]][1]) != currency:
            raise ValueError(f"{symbol} traded in {currency} but is stored in {found}")
