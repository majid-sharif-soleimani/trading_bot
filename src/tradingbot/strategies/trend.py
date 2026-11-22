"""Trend: hold a symbol's slot while adj_close is above its simple moving average."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from pydantic import PositiveInt

from tradingbot.strategies._common import (
    CALC,
    StrictParams,
    check_as_of,
    check_universe,
    history,
    log_skipped,
    share,
)
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio


class TrendParams(StrictParams):
    window: PositiveInt = 200


class Trend:
    name = "trend"
    version = "1"

    def __init__(self, params: TrendParams, universe: Sequence[str]) -> None:
        self._window = params.window
        self._universe = check_universe(universe)
        self._slot = share(len(self._universe))

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        """`window` counts bars, not trading days. A stale symbol uses its last bar.

        Each slot is 1/N (rounded down); slots below trend or without history are cash."""
        check_as_of(as_of, market)
        weights: dict[str, Decimal] = {}
        for s in self._universe:
            closes = history(market, s)
            if len(closes) < self._window:
                log_skipped(s, len(closes), self._window)
                continue
            recent = closes[-self._window :]
            sma = CALC.divide(sum(recent, Decimal(0)), Decimal(self._window))
            if closes[-1] > sma:
                weights[s] = self._slot
        return TargetPortfolio(weights)
