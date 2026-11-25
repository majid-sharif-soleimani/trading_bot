"""Load stored data into backtest engine inputs. The only backtest module that reads the DB."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from functools import partial

from sqlalchemy import select
from sqlalchemy.orm import Session

from tradingbot.backtest.corporate_actions import CorporateActions, derive_corporate_actions
from tradingbot.backtest.supplemental import SupplementalDividend, apply_supplemental
from tradingbot.data.calendars import previous_trading_day, trading_days
from tradingbot.data.tables import FxRateRow, InstrumentRow, PriceRow
from tradingbot.data.universe import UniverseEntry
from tradingbot.domain.market import Bar, FxRate, Instrument

CALENDAR = "XSTO"
BASE_CURRENCY = "SEK"


class InputsError(ValueError):
    """Stored data is missing or unusable for a backtest."""


@dataclass(frozen=True)
class BacktestInputs:
    instruments: tuple[Instrument, ...]
    bars: dict[str, list[Bar]]
    fx_rates: tuple[FxRate, ...]
    sessions: tuple[date, ...]
    corporate_actions: dict[str, CorporateActions]
    last_price_day: date
    data_snapshot: str


def load_inputs(
    session: Session,
    entries: Sequence[UniverseEntry],
    end: date | None,
    supplemental: Sequence[SupplementalDividend],
) -> BacktestInputs:
    """All stored history up to `end` (default: everything) for the universe entries.

    `supplemental` dividends are applied to adj_close before hashing and derivation; entries
    for symbols that are not loaded are ignored.
    """
    instruments = tuple(e.instrument for e in entries)
    bars: dict[str, list[Bar]] = {}
    actions: dict[str, CorporateActions] = {}
    digest = hashlib.sha256()
    for inst in sorted(instruments, key=lambda i: i.symbol):
        stmt = (
            select(PriceRow)
            .join(InstrumentRow, PriceRow.instrument_id == InstrumentRow.id)
            .where(InstrumentRow.symbol == inst.symbol, InstrumentRow.exchange == inst.exchange)
            .order_by(PriceRow.date)
        )
        if end is not None:
            stmt = stmt.where(PriceRow.date <= end)
        rows = list(session.scalars(stmt))
        if not rows:
            raise InputsError(f"no stored prices for {inst.symbol}; run `tradingbot data sync`")
        bars[inst.symbol] = apply_supplemental(
            [Bar(r.date, r.open, r.high, r.low, r.close, r.adj_close, r.volume) for r in rows],
            inst.symbol,
            [x for x in supplemental if end is None or x.ex_date <= end],
            previous_session=partial(previous_trading_day, inst.exchange),
        )
        digest.update(f"inst|{inst.symbol}|{inst.exchange}|{inst.currency}\n".encode())
        for b in bars[inst.symbol]:
            digest.update(f"{inst.symbol}|{b.day}|{b.open}|{b.high}|{b.low}|{b.close}|".encode())
            digest.update(f"{b.adj_close}|{b.volume}\n".encode())
        actions[inst.symbol] = derive_corporate_actions(bars[inst.symbol], symbol=inst.symbol)

    currencies = sorted({i.currency for i in instruments} - {BASE_CURRENCY})
    fx_rates: list[FxRate] = []
    if currencies:
        fx_stmt = (
            select(FxRateRow)
            .where(FxRateRow.quote == BASE_CURRENCY, FxRateRow.base.in_(currencies))
            .order_by(FxRateRow.base, FxRateRow.date)
        )
        if end is not None:
            fx_stmt = fx_stmt.where(FxRateRow.date <= end)
        for r in session.scalars(fx_stmt):
            fx_rates.append(FxRate(r.base, r.quote, r.date, r.rate))
            digest.update(f"fx|{r.base}|{r.date}|{r.rate}\n".encode())
    missing = set(currencies) - {r.base for r in fx_rates}
    if missing:
        raise InputsError(f"no stored FX rates for {', '.join(sorted(missing))}")

    # Sessions stop at the last stored bar: `end` beyond it is clamped by the caller.
    first = min(b[0].day for b in bars.values())
    last = max(b[-1].day for b in bars.values())
    n_bars = sum(len(b) for b in bars.values())
    snapshot = f"{last.isoformat()}:bars={n_bars}:fx={len(fx_rates)}:{digest.hexdigest()[:12]}"
    return BacktestInputs(
        instruments,
        bars,
        tuple(fx_rates),
        tuple(trading_days(CALENDAR, first, last)),
        actions,
        last,
        snapshot,
    )
