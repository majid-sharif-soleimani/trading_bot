"""Engine traders from the trader configuration."""

from datetime import date

from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_types import EngineTrader
from tradingbot.strategies.registry import build_strategy
from tradingbot.traders.config import TraderConfig, budget_share_on


def engine_trader(config: TraderConfig, start: date, end: date) -> EngineTrader:
    """Build the engine input; raises if the trader is disabled."""
    if not config.enabled:
        raise ValueError(f"{config.id}: trader is disabled")
    later = [a for a in config.allocations or () if start < a.from_ <= end]
    return EngineTrader(
        config.id,
        build_strategy(config.strategy, config.params, config.universe),
        tuple(config.universe),
        Schedule(config.schedule),
        budget_share_on(config, start),
        tuple((a.from_, a.budget_share) for a in later),
    )
