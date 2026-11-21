"""Incremental, idempotent sync of instruments, prices and FX rates into the database.

Prices are refetched in full for every instrument because `adj_close` levels depend on
the fetch date (a new dividend or split rescales history). Values are quantized to the
column scale before comparing, so a second identical run writes nothing, and a revised
history updates only the rows that actually differ. Each instrument and each FX pair is
committed on its own; a failure in one is recorded and the run continues.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Row, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tradingbot.data.fx_store import chunked, store_fx_rates
from tradingbot.data.sources import DataSourceError, FxSource, PriceSource
from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.data.universe import UniverseEntry
from tradingbot.domain.market import Bar

log = logging.getLogger(__name__)

PRICE_SOURCE_NAME = "yahoo"
FX_SOURCE_NAME = "riksbank"
HISTORY_START = date(2005, 1, 1)
FX_OVERLAP_DAYS = 10
DEFAULT_FX_PAIRS: tuple[tuple[str, str], ...] = (("EUR", "SEK"), ("USD", "SEK"))

_PRICE_QUANTUM = Decimal("0.00000001")  # Numeric(20, 8)
_PRICE_FIELDS = ("open", "high", "low", "close", "adj_close", "volume", "source")

SessionFactory = Callable[[], Session]


@dataclass(frozen=True)
class InstrumentResult:
    symbol: str
    written: int  # rows inserted or updated
    revised: int  # subset of `written` that changed an already-stored date


@dataclass(frozen=True)
class PairResult:
    base: str
    quote: str
    written: int


@dataclass
class SyncSummary:
    instruments: list[InstrumentResult] = field(default_factory=list)
    pairs: list[PairResult] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def total_written(self) -> int:
        return sum(i.written for i in self.instruments) + sum(p.written for p in self.pairs)


def upsert_instrument(session: Session, inst: UniverseEntry) -> int:
    """Insert or update the instrument keyed by ISIN (only on change); return its id."""
    i = inst.instrument
    row = session.scalar(select(InstrumentRow).where(InstrumentRow.isin == i.isin))
    clash = session.scalar(
        select(InstrumentRow).where(
            InstrumentRow.symbol == i.symbol,
            InstrumentRow.exchange == i.exchange,
            InstrumentRow.isin != i.isin,
        )
    )
    if clash is not None:
        raise ValueError(
            f"{i.symbol} on {i.exchange} already exists under ISIN {clash.isin}, not {i.isin}"
        )
    if row is None:
        row = InstrumentRow(symbol=i.symbol, isin=i.isin, exchange=i.exchange, currency=i.currency)
        session.add(row)
    elif (row.symbol, row.exchange, row.currency) != (i.symbol, i.exchange, i.currency):
        row.symbol, row.exchange, row.currency = i.symbol, i.exchange, i.currency
    session.flush()
    return row.id


def store_bars(
    session: Session, instrument_id: int, bars: Sequence[Bar], source: str
) -> tuple[int, int]:
    """Upsert bars on (instrument_id, date); return (written, revised).

    Bars are deduped by date (last wins) and quantized to 8 decimals first; existing rows
    are updated only if a value differs. The caller commits.
    """
    unique = {
        b.day: {
            "instrument_id": instrument_id,
            "date": b.day,
            "open": b.open.quantize(_PRICE_QUANTUM),
            "high": b.high.quantize(_PRICE_QUANTUM),
            "low": b.low.quantize(_PRICE_QUANTUM),
            "close": b.close.quantize(_PRICE_QUANTUM),
            "adj_close": b.adj_close.quantize(_PRICE_QUANTUM),
            "volume": b.volume,
            "source": source,
        }
        for b in bars
    }
    values = [unique[d] for d in sorted(unique)]
    written = revised = 0
    for chunk in chunked(values):
        stmt = insert(PriceRow).values(list(chunk))
        stmt = stmt.on_conflict_do_update(
            constraint="uq_prices_instrument_id_date",
            set_={f: getattr(stmt.excluded, f) for f in _PRICE_FIELDS},
            where=or_(
                *(
                    getattr(PriceRow, f).is_distinct_from(getattr(stmt.excluded, f))
                    for f in _PRICE_FIELDS
                )
            ),
        )
        # xmax = 0 only for freshly inserted rows; otherwise the row was updated.
        flags: list[Row[tuple[bool]]] = list(
            session.execute(stmt.returning(literal_column("(xmax = 0)")))
        )
        written += len(flags)
        revised += sum(1 for (inserted,) in flags if not inserted)
    return written, revised


def sync_prices(
    session_factory: SessionFactory,
    entry: UniverseEntry,
    source: PriceSource,
    today: date,
    start: date = HISTORY_START,
) -> InstrumentResult:
    bars = source.daily_bars(entry.source_symbol, start, today)
    if not bars:
        raise DataSourceError(f"no bars returned for {entry.source_symbol}")
    with session_factory() as session:
        instrument_id = upsert_instrument(session, entry)
        written, revised = store_bars(session, instrument_id, bars, PRICE_SOURCE_NAME)
        session.commit()
    if revised:
        log.info("%s: %d already-stored bars revised", entry.instrument.symbol, revised)
    return InstrumentResult(entry.instrument.symbol, written, revised)


def sync_fx_pair(
    session_factory: SessionFactory,
    base: str,
    quote: str,
    source: FxSource,
    today: date,
    start: date = HISTORY_START,
) -> PairResult:
    with session_factory() as session:
        latest = session.scalar(
            select(FxRateRow.date)
            .where(FxRateRow.base == base, FxRateRow.quote == quote)
            .order_by(FxRateRow.date.desc())
            .limit(1)
        )
        begin = start if latest is None else max(start, latest - timedelta(days=FX_OVERLAP_DAYS))
        rates = source.daily_rates(base, quote, begin, today)
        written = store_fx_rates(session, rates, FX_SOURCE_NAME)
        session.commit()
    return PairResult(base, quote, written)


def sync_all(
    session_factory: SessionFactory,
    universe: Sequence[UniverseEntry],
    price_source: PriceSource,
    fx_source: FxSource,
    today: date,
    pairs: Sequence[tuple[str, str]] = DEFAULT_FX_PAIRS,
) -> SyncSummary:
    """Sync every instrument and FX pair; one failure does not stop the others."""
    summary = SyncSummary()
    for entry in universe:
        symbol = entry.instrument.symbol
        try:
            summary.instruments.append(sync_prices(session_factory, entry, price_source, today))
        except Exception as exc:  # isolation boundary: one bad instrument must not stop the run
            log.exception("price sync failed for %s", symbol)
            summary.failures.append(f"{symbol}: {exc}")
    for base, quote in pairs:
        try:
            summary.pairs.append(sync_fx_pair(session_factory, base, quote, fx_source, today))
        except Exception as exc:  # isolation boundary: one bad pair must not stop the run
            log.exception("fx sync failed for %s/%s", base, quote)
            summary.failures.append(f"{base}/{quote}: {exc}")
    return summary
