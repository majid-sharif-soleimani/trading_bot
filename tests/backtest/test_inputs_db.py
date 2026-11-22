from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from tradingbot.backtest.inputs import InputsError, load_inputs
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
    inputs = load_inputs(session, [A, B])
    assert set(inputs.bars) == {"AAA", "BBB"}
    assert inputs.last_price_day == DAYS[-1]
    assert inputs.sessions == tuple(DAYS)
    assert len(inputs.fx_rates) == 5
    assert load_inputs(session, [A, B]).data_snapshot == inputs.data_snapshot
    cut = load_inputs(session, [A, B], end=DAYS[2])
    assert cut.last_price_day == DAYS[2]
    assert cut.data_snapshot != inputs.data_snapshot


def test_missing_data_raises(session: Session) -> None:
    _store(session, A, DAYS)
    session.commit()
    with pytest.raises(InputsError, match="BBB"):
        load_inputs(session, [A, B])
