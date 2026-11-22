"""Build a strategy from its config name and params."""

from collections.abc import Mapping, Sequence
from typing import Any

from tradingbot.strategies.base import Strategy
from tradingbot.strategies.buy_and_hold import BuyAndHold, BuyAndHoldParams
from tradingbot.strategies.momentum import Momentum, MomentumParams
from tradingbot.strategies.trend import Trend, TrendParams

_REGISTRY: dict[str, tuple[Any, Any]] = {
    "buy_and_hold": (BuyAndHoldParams, BuyAndHold),
    "trend": (TrendParams, Trend),
    "momentum": (MomentumParams, Momentum),
}
STRATEGY_NAMES = tuple(_REGISTRY)


def build_strategy(name: str, params: Mapping[str, Any], universe: Sequence[str]) -> Strategy:
    """Raise ValueError for unknown names, bad params or an invalid universe."""
    try:
        params_cls, strategy_cls = _REGISTRY[name]
    except KeyError:
        raise ValueError(f"unknown strategy {name!r}; known: {', '.join(STRATEGY_NAMES)}") from None
    strategy: Strategy = strategy_cls(params_cls.model_validate(dict(params)), universe)
    return strategy
