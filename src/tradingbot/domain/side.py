"""Order side, shared by the cost model, coordinator, risk rules and backtest engine."""

from enum import Enum


class Side(Enum):
    BUY = "BUY"
    SELL = "SELL"
