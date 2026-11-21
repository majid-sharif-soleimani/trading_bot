from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from tradingbot.data.fx_store import FxRateNotFoundError, fx_rate, store_fx_rates
from tradingbot.data.tables import FxRateRow
from tradingbot.domain.market import FxRate

pytestmark = pytest.mark.db

FRI = date(2024, 6, 14)
SAT = date(2024, 6, 15)
EVE = date(2024, 6, 21)  # Midsummer Eve, no fixing


def eur(day: date, rate: str) -> FxRate:
    return FxRate("EUR", "SEK", day, Decimal(rate))


@pytest.fixture
def session(
    db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Session]:
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    command.upgrade(Config("alembic.ini"), "head")
    with Session(db_engine) as s:
        s.execute(delete(FxRateRow))
        s.commit()
        yield s
        s.rollback()
        s.execute(delete(FxRateRow))
        s.commit()


def test_store_is_idempotent_and_updates_changes(session: Session) -> None:
    rates = [eur(FRI, "11.5"), eur(date(2024, 6, 13), "11.4")]
    assert store_fx_rates(session, rates, "riksbank") == 2
    assert store_fx_rates(session, rates, "riksbank") == 0
    assert store_fx_rates(session, [eur(FRI, "11.6")], "riksbank") == 1
    assert session.scalar(select(func.count()).select_from(FxRateRow)) == 2
    assert fx_rate(session, "EUR", "SEK", FRI) == Decimal("11.6")
    assert store_fx_rates(session, [], "riksbank") == 0


def test_weekend_and_holiday_use_prior_banking_day(session: Session) -> None:
    store_fx_rates(
        session,
        [eur(FRI, "11.5"), eur(date(2024, 6, 20), "11.4"), eur(date(2024, 6, 24), "11.7")],
        "riksbank",
    )
    assert fx_rate(session, "EUR", "SEK", SAT) == Decimal("11.5")
    assert fx_rate(session, "EUR", "SEK", EVE) == Decimal("11.4")
    assert fx_rate(session, "EUR", "SEK", FRI) == Decimal("11.5")


def test_no_look_ahead(session: Session) -> None:
    store_fx_rates(session, [eur(date(2024, 6, 17), "11.5")], "riksbank")
    with pytest.raises(FxRateNotFoundError):
        fx_rate(session, "EUR", "SEK", SAT)


def test_staleness(session: Session) -> None:
    store_fx_rates(session, [eur(FRI, "11.5")], "riksbank")
    assert fx_rate(session, "EUR", "SEK", date(2024, 6, 21)) == Decimal("11.5")  # 7 days
    with pytest.raises(FxRateNotFoundError, match="EUR/SEK"):
        fx_rate(session, "EUR", "SEK", date(2024, 6, 22))
    assert fx_rate(session, "EUR", "SEK", date(2024, 6, 22), max_stale_days=8) == Decimal("11.5")


def test_same_currency_and_inverse(session: Session) -> None:
    assert fx_rate(session, "SEK", "SEK", FRI) == Decimal(1)
    store_fx_rates(session, [eur(FRI, "8")], "riksbank")
    assert fx_rate(session, "SEK", "EUR", FRI) == Decimal("0.1250000000")
    store_fx_rates(session, [eur(date(2024, 6, 13), "3")], "riksbank")
    assert fx_rate(session, "SEK", "EUR", date(2024, 6, 13)) == Decimal("0.3333333333")


def test_more_recent_inverse_wins(session: Session) -> None:
    store_fx_rates(session, [eur(date(2024, 6, 13), "10")], "riksbank")
    store_fx_rates(session, [FxRate("SEK", "EUR", FRI, Decimal("0.2"))], "other")
    assert fx_rate(session, "EUR", "SEK", FRI) == Decimal("5.0000000000")
