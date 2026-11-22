"""Buy-and-hold benchmark: fixed target weights."""

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import field_validator

from tradingbot.strategies._common import (
    StrictParams,
    check_as_of,
    check_universe,
    history,
    share,
    to_decimal,
)
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio


class BuyAndHoldParams(StrictParams):
    weights: Mapping[str, Decimal] | None = None

    @field_validator("weights", mode="before")
    @classmethod
    def _floats(cls, v: Any) -> Any:
        if isinstance(v, Mapping):
            return {k: to_decimal(x) for k, x in v.items()}
        return v


class BuyAndHold:
    name = "buy_and_hold"
    version = "1"

    def __init__(self, params: BuyAndHoldParams, universe: Sequence[str]) -> None:
        uni = check_universe(universe)
        if params.weights is None:
            w = share(len(uni))
            self._weights = {s: w for s in uni}
        else:
            if any(x.as_tuple().exponent < -6 for x in params.weights.values()):  # type: ignore[operator]
                raise ValueError("weights must have at most 6 decimal places")
            if any(x < 0 or x > 1 for x in params.weights.values()):
                raise ValueError("weights must be within [0, 1]")
            if sum(params.weights.values(), Decimal(0)) > 1:
                raise ValueError("weights must sum to at most 1")
            extra = set(params.weights) - set(uni)
            if extra:
                raise ValueError(f"weights for symbols outside universe: {sorted(extra)}")
            self._weights = dict(params.weights)

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        """Fixed weights, the same targets every time: the engine must trade this once,
        not on a periodic rebalance. A symbol with no bar yet gets none (cash); a stale
        symbol still gets its target, so the engine must enforce "do not trade" on
        missing bars.

        Fixed weights; symbols without a bar yet get none (their share stays cash)."""
        check_as_of(as_of, market)
        return TargetPortfolio(
            {s: w for s, w in self._weights.items() if w > 0 and history(market, s)}
        )
