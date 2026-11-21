from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Engine, UniqueConstraint, text
from sqlalchemy.exc import IntegrityError

from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.db import Base


def _names(table: str, kind: type) -> set[str]:
    return {str(c.name) for c in Base.metadata.tables[table].constraints if isinstance(c, kind)}


def test_metadata_tables_and_constraints() -> None:
    assert {"instruments", "prices", "fx_rates"} <= set(Base.metadata.tables)
    assert "uq_instruments_symbol_exchange" in _names("instruments", UniqueConstraint)
    assert "uq_instruments_isin" in _names("instruments", UniqueConstraint)
    assert "uq_prices_instrument_id_date" in _names("prices", UniqueConstraint)
    assert "uq_fx_rates_base_quote_date" in _names("fx_rates", UniqueConstraint)
    assert "ck_prices_prices_positive" in _names("prices", CheckConstraint)
    assert "ck_fx_rates_rate_positive" in _names("fx_rates", CheckConstraint)
    fks = Base.metadata.tables["prices"].foreign_keys
    assert {fk.target_fullname for fk in fks} == {"instruments.id"}


@pytest.mark.db
def test_migration_roundtrip_and_constraints(
    db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    try:
        with db_engine.connect() as conn:
            diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diffs == []

        from sqlalchemy.orm import Session

        price = Decimal("123.12345678")
        rate = Decimal("11.1234567891")
        with Session(db_engine) as s:
            inst = InstrumentRow(
                symbol="VOLV-B", isin="SE0000115446", exchange="XSTO", currency="SEK"
            )
            s.add(inst)
            s.flush()
            s.add(
                PriceRow(
                    instrument_id=inst.id,
                    date=date(2024, 1, 2),
                    open=price,
                    high=price,
                    low=price,
                    close=price,
                    adj_close=price,
                    volume=5,
                    source="t",
                )
            )
            s.add(FxRateRow(base="EUR", quote="SEK", date=date(2024, 1, 2), rate=rate, source="t"))
            s.commit()
        with Session(db_engine) as s:
            assert s.query(PriceRow).one().close == price
            assert s.query(FxRateRow).one().rate == rate
            iid = s.query(InstrumentRow).one().id

        def rejected(sql: str, **params: object) -> None:
            with pytest.raises(IntegrityError), db_engine.begin() as conn:
                conn.execute(text(sql), params)

        rejected(
            "INSERT INTO instruments (symbol, isin, exchange, currency) "
            "VALUES ('Z', 'SE0000115446', 'XSTO', 'SEK')"
        )
        rejected(
            "INSERT INTO instruments (symbol, isin, exchange, currency) "
            "VALUES ('VOLV-B', 'US0378331005', 'XSTO', 'SEK')"
        )
        price_sql = (
            "INSERT INTO prices (instrument_id, date, open, high, low, close, adj_close,"
            " volume, source) VALUES (:i, :d, :o, :h, :l, :c, 1, :v, 't')"
        )
        ok = {"i": iid, "d": date(2024, 1, 3), "o": 2, "h": 3, "l": 1, "c": 2, "v": 1}
        rejected(price_sql, **{**ok, "d": date(2024, 1, 2)})  # duplicate day
        rejected(price_sql, **{**ok, "o": 0, "l": 0})  # non-positive
        rejected(price_sql, **{**ok, "l": 4})  # low > high
        rejected(price_sql, **{**ok, "v": -1})
        fx_sql = (
            "INSERT INTO fx_rates (base, quote, date, rate, source) VALUES (:b, :q, :d, :r, 't')"
        )
        fx_ok = {"b": "EUR", "q": "SEK", "d": date(2024, 1, 3), "r": 1}
        rejected(fx_sql, **{**fx_ok, "d": date(2024, 1, 2)})
        rejected(fx_sql, **{**fx_ok, "r": 0})
        rejected(fx_sql, **{**fx_ok, "q": "EUR"})
    finally:
        command.downgrade(cfg, "base")
    with db_engine.connect() as conn:
        tables = set(
            conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            ).scalars()
        )
    assert not {"instruments", "prices", "fx_rates"} & tables
