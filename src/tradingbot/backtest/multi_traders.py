"""Engine traders from the trader configuration."""

from datetime import date

from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_types import EngineTrader
from tradingbot.strategies.registry import build_strategy
from tradingbot.traders.config import TraderConfig, budget_share_on


def engine_trader(config: TraderConfig, start: date, end: date) -> EngineTrader:
    """Build the engine input.

    Raises if the trader is disabled or its share changes within the window (T3.6f).
    """
    if not config.enabled:
        raise ValueError(f"{config.id}: trader is disabled")
    share = budget_share_on(config, start)
    for a in config.allocations or ():
        if start < a.from_ <= end and a.budget_share != share:
            raise ValueError(f"{config.id}: share changes on {a.from_}; only constant shares")
    return EngineTrader(
        config.id,
        build_strategy(config.strategy, config.params, config.universe),
        tuple(config.universe),
        Schedule(config.schedule),
        share,
    )
