"""Storage and lookup of daily FX rates in `fx_rates`."""

from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tradingbot.data.tables import FxRateRow
from tradingbot.domain.market import FxRate

# Matches the Numeric(20, 10) column; inverse rates are quantized to this.
_RATE_QUANTUM = Decimal("0.0000000001")


# Rows per INSERT statement, to stay well under the driver's bind-parameter limit.
CHUNK_SIZE = 1000


def chunked[T](items: Sequence[T], size: int = CHUNK_SIZE) -> Iterator[Sequence[T]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


class FxRateNotFoundError(LookupError):
    """No stored rate within the allowed staleness window."""


def store_fx_rates(session: Session, rates: list[FxRate], source: str) -> int:
    """Upsert rates on (base, quote, date); return the number of rows written.

    Existing rows are updated only if rate or source differ, so re-running with
    identical data writes nothing. The caller commits.
    """
    # Dedupe on (base, quote, day), last one wins, and quantize to the column scale
    # before comparing, so unchanged data never counts as a change.
    unique = {
        (r.base, r.quote, r.day): {
            "base": r.base,
            "quote": r.quote,
            "date": r.day,
            "rate": r.rate.quantize(_RATE_QUANTUM),
            "source": source,
        }
        for r in rates
    }
    values = list(unique.values())
    written = 0
    for chunk in chunked(values):
        stmt = insert(FxRateRow).values(list(chunk))
        stmt = stmt.on_conflict_do_update(
            constraint="uq_fx_rates_base_quote_date",
            set_={"rate": stmt.excluded.rate, "source": stmt.excluded.source},
            where=(FxRateRow.rate.is_distinct_from(stmt.excluded.rate))
            | (FxRateRow.source.is_distinct_from(stmt.excluded.source)),
        )
        written += len(session.execute(stmt.returning(FxRateRow.id)).all())
    return written


def _latest(
    session: Session, base: str, quote: str, on: date, earliest: date
) -> tuple[date, Decimal] | None:
    row = session.execute(
        select(FxRateRow.date, FxRateRow.rate)
        .where(
            FxRateRow.base == base,
            FxRateRow.quote == quote,
            FxRateRow.date <= on,  # never look ahead
            FxRateRow.date >= earliest,
        )
        .order_by(FxRateRow.date.desc())
        .limit(1)
    ).first()
    return None if row is None else (row[0], row[1])


def fx_rate(session: Session, base: str, quote: str, on: date, max_stale_days: int = 7) -> Decimal:
    """Rate (`quote` per one `base`) for `on`, or the latest earlier published one.

    Falls back over weekends and holidays up to `max_stale_days` back, else raises
    `FxRateNotFoundError`. If only the inverse pair is stored it returns 1/rate
    quantized to 10 decimals. If both exist, the more recent one wins (direct on ties).
    """
    if base == quote:
        return Decimal(1)
    earliest = on - timedelta(days=max_stale_days)
    direct = _latest(session, base, quote, on, earliest)
    inverse = _latest(session, quote, base, on, earliest)
    if direct is not None and (inverse is None or direct[0] >= inverse[0]):
        return direct[1]
    if inverse is not None:
        return (Decimal(1) / inverse[1]).quantize(_RATE_QUANTUM)
    raise FxRateNotFoundError(
        f"no {base}/{quote} rate within {max_stale_days} days up to {on.isoformat()}"
    )
