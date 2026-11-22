from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from tradingbot.data.fx_store import store_fx_rates
from tradingbot.data.quality import build_report
from tradingbot.data.sources import DataSourceError
from tradingbot.data.sync import sync_all
from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.data.universe import UniverseEntry
from tradingbot.domain.market import Bar, FxRate, Instrument

pytestmark = pytest.mark.db

TODAY = date(2024, 6, 14)
DAYS = [date(2024, 6, 10) + timedelta(days=i) for i in range(5)]  # Mon-Fri, all XSTO sessions
A = UniverseEntry(Instrument("AAA", "IE00B4L5Y983", "XSTO", "SEK"), "AAA.ST")
B = UniverseEntry(Instrument("BBB", "SE0001493776", "XSTO", "SEK"), "BBB.ST")


def bars(adj_scale: str = "1") -> list[Bar]:
    return [
        Bar(
            d,
            Decimal("100.1234567"),
            Decimal("101"),
            Decimal("99"),
            Decimal("100"),
            Decimal("100") * Decimal(adj_scale) + i,
            1000,
        )
        for i, d in enumerate(DAYS)
    ]


class FakePrices:
    def __init__(self, data: dict[str, list[Bar] | Exception]) -> None:
        self.data = data

    def daily_bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        result = self.data[symbol]
        if isinstance(result, Exception):
            raise result
        return result


class FakeFx:
    def __init__(self) -> None:
        self.calls: list[tuple[str, date]] = []

    def daily_rates(self, base: str, quote: str, start: date, end: date) -> list[FxRate]:
        self.calls.append((base, start))
        return [FxRate(base, quote, d, Decimal("11.5")) for d in DAYS if start <= d <= end]


@pytest.fixture
def factory(db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    command.upgrade(Config("alembic.ini"), "head")

    def clean() -> None:
        with Session(db_engine) as s:
            for table in (PriceRow, InstrumentRow, FxRateRow):
                s.execute(delete(table))
            s.commit()

    clean()
    yield lambda: Session(db_engine)
    clean()


def count(session: Session, table: type) -> int:
    return session.scalar(select(func.count()).select_from(table)) or 0


def test_first_sync_stores_and_second_writes_nothing(factory) -> None:  # type: ignore[no-untyped-def]
    prices = FakePrices({"AAA.ST": bars(), "BBB.ST": bars()})
    fx = FakeFx()
    first = sync_all(factory, [A, B], prices, fx, TODAY)
    assert first.ok
    assert [i.written for i in first.instruments] == [5, 5]
    assert [p.written for p in first.pairs] == [5, 5]
    second = sync_all(factory, [A, B], prices, fx, TODAY)
    assert second.ok
    assert second.total_written == 0
    with factory() as s:
        assert count(s, InstrumentRow) == 2
        assert count(s, PriceRow) == 10
        assert count(s, FxRateRow) == 10
        stored = s.scalars(select(PriceRow.open).limit(1)).one()
        assert stored == Decimal("100.12345670")  # quantized, no spurious revisions


def test_fx_is_incremental_with_overlap(factory) -> None:  # type: ignore[no-untyped-def]
    prices = FakePrices({"AAA.ST": bars()})
    fx = FakeFx()
    sync_all(factory, [A], prices, fx, TODAY)
    fx.calls.clear()
    sync_all(factory, [A], prices, fx, TODAY)
    assert fx.calls[0] == ("EUR", DAYS[-1] - timedelta(days=10))


def test_revised_adj_close_updates_only_changed_rows(factory) -> None:  # type: ignore[no-untyped-def]
    sync_all(factory, [A], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    revised = bars()
    # A new dividend rescales only the earlier bars.
    revised = [
        b if i >= 3 else Bar(b.day, b.open, b.high, b.low, b.close, b.adj_close - 1, b.volume)
        for i, b in enumerate(revised)
    ]
    summary = sync_all(factory, [A], FakePrices({"AAA.ST": revised}), FakeFx(), TODAY)
    assert summary.instruments[0].written == 3
    assert summary.instruments[0].revised == 3
    with factory() as s:
        assert count(s, PriceRow) == 5


def test_adj_close_noise_is_not_a_revision(factory) -> None:  # type: ignore[no-untyped-def]
    sync_all(factory, [A], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    # Yahoo's adjclose differs by ~1e-6 relative between identical requests.
    noisy = [
        Bar(b.day, b.open, b.high, b.low, b.close, b.adj_close * Decimal("1.000005"), b.volume)
        for b in bars()
    ]
    summary = sync_all(factory, [A], FakePrices({"AAA.ST": noisy}), FakeFx(), TODAY)
    assert summary.instruments[0].written == 0


def test_adj_close_change_above_tolerance_is_a_revision(factory) -> None:  # type: ignore[no-untyped-def]
    sync_all(factory, [A], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    changed = [
        Bar(b.day, b.open, b.high, b.low, b.close, b.adj_close * Decimal("1.00002"), b.volume)
        for b in bars()
    ]
    summary = sync_all(factory, [A], FakePrices({"AAA.ST": changed}), FakeFx(), TODAY)
    assert summary.instruments[0].revised == 5


def test_filler_bars_on_non_trading_days_are_dropped(factory) -> None:  # type: ignore[no-untyped-def]
    saturday, sunday = date(2024, 6, 8), date(2024, 6, 9)
    one = Decimal("100")
    extra = [Bar(saturday, one, one, one, one, one, 0), Bar(sunday, one, one, one, one, one, 7)]
    summary = sync_all(factory, [A], FakePrices({"AAA.ST": [*extra, *bars()]}), FakeFx(), TODAY)
    result = summary.instruments[0]
    assert (result.written, result.dropped) == (6, 1)
    with factory() as s:
        stored = set(s.scalars(select(PriceRow.date)))
    assert saturday not in stored and sunday in stored  # traded volume: kept, reported


def test_history_start_cuts_and_deletes_earlier_rows(factory) -> None:  # type: ignore[no-untyped-def]
    sync_all(factory, [A], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    cut = UniverseEntry(A.instrument, A.source_symbol, history_start=DAYS[2])
    first = sync_all(factory, [cut], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    assert (first.instruments[0].written, first.instruments[0].deleted) == (0, 2)
    second = sync_all(factory, [cut], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    assert (second.instruments[0].written, second.instruments[0].deleted) == (0, 0)
    with factory() as s:
        assert min(s.scalars(select(PriceRow.date))) == DAYS[2]


def test_failing_instrument_does_not_stop_others(factory) -> None:  # type: ignore[no-untyped-def]
    prices = FakePrices({"AAA.ST": DataSourceError("boom"), "BBB.ST": bars()})
    summary = sync_all(factory, [A, B], prices, FakeFx(), TODAY)
    assert not summary.ok
    assert len(summary.failures) == 1
    assert "AAA" in summary.failures[0]
    assert [i.symbol for i in summary.instruments] == ["BBB"]


def test_unexpected_error_does_not_stop_run(factory) -> None:  # type: ignore[no-untyped-def]
    prices = FakePrices({"AAA.ST": ValueError("bad"), "BBB.ST": bars()})
    summary = sync_all(factory, [A, B], prices, FakeFx(), TODAY)
    assert len(summary.failures) == 1
    assert [i.symbol for i in summary.instruments] == ["BBB"]


def test_symbol_clash_under_other_isin_fails_clearly(factory) -> None:  # type: ignore[no-untyped-def]
    other = UniverseEntry(Instrument("AAA", "SE0001493776", "XSTO", "SEK"), "AAA2.ST")
    prices = FakePrices({"AAA.ST": bars(), "AAA2.ST": bars()})
    summary = sync_all(factory, [A, other], prices, FakeFx(), TODAY)
    assert len(summary.failures) == 1
    assert "already exists under ISIN" in summary.failures[0]


def test_large_history_is_chunked_and_deduped(factory) -> None:  # type: ignore[no-untyped-def]
    start = date(2005, 1, 3)  # first day inside the calendar bounds (needed by the filler check)
    many = [
        Bar(
            start + timedelta(days=i),
            Decimal(10),
            Decimal(10),
            Decimal(10),
            Decimal(10),
            Decimal(10),
            1,
        )
        for i in range(2500)
    ]
    summary = sync_all(factory, [A], FakePrices({"AAA.ST": [*many, many[0]]}), FakeFx(), TODAY)
    assert summary.instruments[0].written == 2500


def test_fx_store_dedupes_and_chunks(factory) -> None:  # type: ignore[no-untyped-def]
    start = date(2000, 1, 1)
    rates = [
        FxRate("EUR", "SEK", start + timedelta(days=i), Decimal("11.123456789012"))
        for i in range(2100)
    ]
    with factory() as s:
        assert store_fx_rates(s, [*rates, rates[0]], "riksbank") == 2100
        assert store_fx_rates(s, rates, "riksbank") == 0
        s.commit()


def test_quality_report_from_db(factory) -> None:  # type: ignore[no-untyped-def]
    sync_all(factory, [A], FakePrices({"AAA.ST": bars()}), FakeFx(), TODAY)
    with factory() as s:
        report = build_report(s, TODAY)
    assert {c.subject for c in report.coverage} == {"AAA", "EUR/SEK", "USD/SEK"}
    assert all(f.kind != "gap" for f in report.findings)
