"""Relative momentum: hold the top_n symbols by total return over a lookback."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from pydantic import NonNegativeInt, PositiveInt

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


class MomentumParams(StrictParams):
    lookback: PositiveInt = 126
    skip: NonNegativeInt = 0
    top_n: PositiveInt = 1


class Momentum:
    name = "momentum"
    version = "1"

    def __init__(self, params: MomentumParams, universe: Sequence[str]) -> None:
        self._universe = check_universe(universe)
        if params.top_n > len(self._universe):
            raise ValueError("top_n must not exceed universe size")
        self._p = params
        self._slot = share(params.top_n)

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        """`lookback` and `skip` count bars, not trading days.

        Top_n by return, ties by symbol name; unfilled slots stay cash.
        """
        check_as_of(as_of, market)
        p = self._p
        scored: list[tuple[Decimal, str]] = []
        for s in self._universe:
            closes = history(market, s)
            need = p.lookback + p.skip + 1
            if len(closes) < need:
                log_skipped(s, len(closes), need)
                continue
            end = closes[len(closes) - 1 - p.skip]
            start = closes[len(closes) - 1 - p.skip - p.lookback]
            if start <= 0:
                log_skipped(s, len(closes), need)
                continue
            scored.append((CALC.divide(end, start), s))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return TargetPortfolio({s: self._slot for _, s in scored[: p.top_n]})
