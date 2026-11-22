"""Shared helpers for the built-in strategies."""

import logging
from collections.abc import Sequence
from datetime import date
from decimal import ROUND_DOWN, Context, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict

from tradingbot.strategies.base import MarketSnapshot

log = logging.getLogger(__name__)
WEIGHT_PLACES = Decimal("0.000001")
# Explicit local context for ratios and averages.
CALC = Context(prec=28)


class StrictParams(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


def to_decimal(value: Any) -> Any:
    """Accept YAML ints and floats; floats go through str, so 0.4 means exactly 0.4."""
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def share(n: int) -> Decimal:
    """1/n rounded down to 6 places; the residual stays in cash."""
    return CALC.divide(Decimal(1), Decimal(n)).quantize(WEIGHT_PLACES, rounding=ROUND_DOWN)


def check_universe(universe: Sequence[str]) -> tuple[str, ...]:
    uni = tuple(universe)
    if not uni:
        raise ValueError("universe must not be empty")
    if len(set(uni)) != len(uni):
        raise ValueError("universe must not contain duplicates")
    return uni


def check_as_of(as_of: date, market: MarketSnapshot) -> None:
    if as_of != market.as_of:
        raise ValueError(f"as_of {as_of} does not match market.as_of {market.as_of}")


def log_skipped(symbol: str, bars: int, needed: int) -> None:
    log.debug("skipping %s: %d bars, need %d", symbol, bars, needed)


def history(market: MarketSnapshot, symbol: str) -> tuple[Decimal, ...]:
    """adj_close series up to as_of; empty if the symbol is absent from the snapshot."""
    if symbol not in market.symbols:
        return ()
    return market.adj_closes(symbol)
