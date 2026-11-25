from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from tradingbot.backtest.inputs import InputsError, load_inputs
from tradingbot.backtest.supplemental import SupplementalDividend, SupplementalError
from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.data.universe import UniverseEntry
from tradingbot.domain.market import Instrument

pytestmark = pytest.mark.db

DAYS = [date(2024, 6, 10) + timedelta(days=i) for i in range(5)]  # Mon-Fri, XSTO sessions
A = UniverseEntry(Instrument("AAA", "SE0000108656", "XSTO", "SEK"), "AAA.ST")
B = UniverseEntry(Instrument("BBB", "DE0007164600", "XETR", "EUR"), "BBB.DE", benchmark=True)


def _clean(engine: Engine) -> None:
    with Session(engine) as s:
        for table in (PriceRow, InstrumentRow, FxRateRow):
            s.execute(delete(table))
        s.commit()


@pytest.fixture
def session(db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    command.upgrade(Config("alembic.ini"), "head")
    _clean(db_engine)
    with Session(db_engine) as s:
        yield s
    _clean(db_engine)


def _store(s: Session, entry: UniverseEntry, days: list[date]) -> None:
    inst = entry.instrument
    row = InstrumentRow(symbol=inst.symbol, isin=inst.isin, exchange=inst.exchange)
    row.currency = inst.currency
    s.add(row)
    s.flush()
    for d in days:
        p = Decimal(100)
        s.add(
            PriceRow(
                instrument_id=row.id,
                date=d,
                open=p,
                high=p,
                low=p,
                close=p,
                adj_close=p,
                volume=1,
                source="test",
            )
        )


def test_load_inputs_and_deterministic_snapshot(session: Session) -> None:
    _store(session, A, DAYS)
    _store(session, B, DAYS)
    for d in DAYS:
        session.add(FxRateRow(base="EUR", quote="SEK", date=d, rate=Decimal("11"), source="test"))
    session.commit()
    inputs = load_inputs(session, [A, B], None, ())
    assert set(inputs.bars) == {"AAA", "BBB"}
    assert inputs.last_price_day == DAYS[-1]
    assert inputs.sessions == tuple(DAYS)
    assert len(inputs.fx_rates) == 5
    assert load_inputs(session, [A, B], None, ()).data_snapshot == inputs.data_snapshot
    cut = load_inputs(session, [A, B], DAYS[2], ())
    assert cut.last_price_day == DAYS[2]
    assert cut.data_snapshot != inputs.data_snapshot


def test_missing_data_raises(session: Session) -> None:
    _store(session, A, DAYS)
    session.commit()
    with pytest.raises(InputsError, match="BBB"):
        load_inputs(session, [A, B], None, ())


def test_supplemental_dividend_changes_snapshot_and_derives_cash(session: Session) -> None:
    _store(session, A, DAYS)
    session.commit()
    item = SupplementalDividend("AAA", DAYS[2], Decimal("2"), "https://example.invalid/a")
    plain = load_inputs(session, [A], None, ())
    fixed = load_inputs(session, [A], None, [item])
    assert fixed.data_snapshot != plain.data_snapshot
    (div,) = fixed.corporate_actions["AAA"].dividends
    assert (div.ex_date, div.amount) == (DAYS[2], Decimal("2.0000"))
    assert plain.corporate_actions["AAA"].dividends == ()
    # A symbol that is not loaded is ignored; stored rows stay untouched.
    other = SupplementalDividend("ZZZ", DAYS[2], Decimal("2"), "s")
    assert load_inputs(session, [A], None, [other]).data_snapshot == plain.data_snapshot
    assert load_inputs(session, [A], None, ()).bars["AAA"][0].adj_close == Decimal(100)


def test_end_before_and_on_the_ex_date(session: Session) -> None:
    _store(session, A, DAYS)
    session.commit()
    item = SupplementalDividend("AAA", DAYS[2], Decimal("2"), "s")
    before = load_inputs(session, [A], DAYS[1], [item])
    assert before.corporate_actions["AAA"].dividends == ()
    assert before.bars["AAA"][0].adj_close == Decimal(100)
    on = load_inputs(session, [A], DAYS[2], [item])
    assert [d.ex_date for d in on.corporate_actions["AAA"].dividends] == [DAYS[2]]


def test_stored_gap_before_the_ex_date_raises(session: Session) -> None:
    _store(session, A, [DAYS[0], DAYS[2], DAYS[3]])  # DAYS[1] is a trading day without a bar
    session.commit()
    item = SupplementalDividend("AAA", DAYS[2], Decimal("2"), "s")
    with pytest.raises(SupplementalError, match="previous trading day"):
        load_inputs(session, [A], None, [item])
