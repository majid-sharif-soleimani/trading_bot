"""Strategy contract: Strategy protocol and its read-only inputs and outputs.

A MarketSnapshot never stores or exposes bars after `as_of`, so a strategy
cannot look ahead. Strategies get no broker, database or clock access.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, Inexact, localcontext
from itertools import pairwise
from types import MappingProxyType
from typing import Protocol

from tradingbot.domain.market import Bar

_ONE = Decimal(1)
_ZERO = Decimal(0)


def _check_symbol(symbol: object) -> None:
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError(f"symbol must be a non-empty str, got {symbol!r}")


def _exact_sum(values: Iterable[Decimal]) -> Decimal:
    """Sum without rounding; raises ValueError if it cannot be exact."""
    with localcontext() as ctx:
        ctx.prec = 500
        ctx.traps[Inexact] = True
        try:
            return sum(values, _ZERO)
        except Inexact:
            raise ValueError("weights cannot be summed exactly") from None


class MarketSnapshot:
    """Bars per symbol up to and including `as_of`, immutable once built."""

    def __init__(self, as_of: date, bars: Mapping[str, Iterable[Bar]]) -> None:
        self._as_of = as_of
        data: dict[str, tuple[Bar, ...]] = {}
        for symbol, series in bars.items():
            full = tuple(series)
            for prev, cur in pairwise(full):
                if cur.day <= prev.day:
                    raise ValueError(f"bars for {symbol} must be ascending with unique days")
            kept = tuple(b for b in full if b.day <= as_of)
            data[symbol] = kept
        self._bars: Mapping[str, tuple[Bar, ...]] = MappingProxyType(data)

    @property
    def as_of(self) -> date:
        return self._as_of

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(self._bars)

    def bars(self, symbol: str) -> tuple[Bar, ...]:
        return self._bars[symbol]

    def last_bar(self, symbol: str) -> Bar | None:
        series = self._bars[symbol]
        return series[-1] if series else None

    def closes(self, symbol: str, lookback: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.close for b in self._tail(symbol, lookback))

    def adj_closes(self, symbol: str, lookback: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.adj_close for b in self._tail(symbol, lookback))

    def has_bar_on(self, symbol: str, day: date) -> bool:
        if day > self._as_of:
            raise ValueError(f"{day} is after as_of {self._as_of}")
        return any(b.day == day for b in self._bars[symbol])

    def _tail(self, symbol: str, lookback: int | None) -> tuple[Bar, ...]:
        series = self._bars[symbol]
        if lookback is None:
            return series
        if lookback < 0:
            raise ValueError("lookback must not be negative")
        return series[len(series) - lookback :] if lookback else ()


class PositionsView:
    """Read-only long-only positions: symbol -> quantity."""

    def __init__(self, quantities: Mapping[str, Decimal]) -> None:
        for symbol, qty in quantities.items():
            _check_symbol(symbol)
            if not isinstance(qty, Decimal) or not qty.is_finite() or qty < 0:
                raise ValueError(f"quantity for {symbol} must be a finite Decimal >= 0")
        self._q: Mapping[str, Decimal] = MappingProxyType(dict(quantities))

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(self._q)

    def quantity(self, symbol: str) -> Decimal:
        return self._q.get(symbol, _ZERO)


@dataclass(frozen=True, eq=True, unsafe_hash=False)
class TargetPortfolio:
    """Long-only target weights in [0, 1] summing to at most 1; the rest is cash.

    Unhashable on purpose: it holds a mapping.
    """

    __hash__ = None  # type: ignore[assignment]

    weights: Mapping[str, Decimal]

    def __post_init__(self) -> None:
        for symbol, w in self.weights.items():
            _check_symbol(symbol)
            if not isinstance(w, Decimal) or not w.is_finite():
                raise ValueError(f"weight for {symbol} must be a finite Decimal")
            if w < 0 or w > _ONE:
                raise ValueError(f"weight for {symbol} must be within [0, 1]")
        total = _exact_sum(self.weights.values())
        if total > _ONE:
            raise ValueError(f"weights sum to {total}, more than 1")
        object.__setattr__(self, "weights", MappingProxyType(dict(self.weights)))

    @property
    def cash_weight(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 500
            ctx.traps[Inexact] = True
            return _ONE - _exact_sum(self.weights.values())

    def validate_against(self, snapshot: MarketSnapshot) -> None:
        known = set(snapshot.symbols)
        missing = sorted(set(self.weights) - known)
        if missing:
            raise ValueError(f"symbols not in market snapshot: {missing}")


class Strategy(Protocol):
    name: str
    version: str

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        """Return target weights. The caller (engine, T2.4) must pass as_of == market.as_of."""
        ...
