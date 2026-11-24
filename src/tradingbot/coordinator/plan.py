"""Coordinator planning: per-trader sizing and netting into one order per symbol.

Pure functions, no database, broker or clock. `fx` maps each symbol to SEK per
unit of its instrument currency (SEK symbols: 1), so the coordinator needs no
instrument table.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Context, Decimal, localcontext
from types import MappingProxyType

from tradingbot.domain.side import Side
from tradingbot.strategies.base import TargetPortfolio, check_symbol

_ZERO = Decimal(0)


def _check_money(name: str, value: object, *, positive: bool) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if value < 0 or (positive and value == 0):
        raise ValueError(f"{name} must be {'> 0' if positive else '>= 0'}")
    return value


def _check_integral(name: str, value: Decimal) -> None:
    if value != value.to_integral_value():
        raise ValueError(f"{name} must be a whole number of shares, got {value}")


@dataclass(frozen=True)
class TraderInput:
    trader_id: str
    budget_sek: Decimal
    target: TargetPortfolio
    holdings: Mapping[str, Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.trader_id, str) or not self.trader_id:
            raise ValueError("trader_id must be a non-empty str")
        _check_money(f"budget_sek of {self.trader_id}", self.budget_sek, positive=False)
        for symbol, qty in self.holdings.items():
            check_symbol(symbol)
            _check_money(f"holding {symbol} of {self.trader_id}", qty, positive=False)
            _check_integral(f"holding {symbol} of {self.trader_id}", qty)
        object.__setattr__(self, "holdings", MappingProxyType(dict(self.holdings)))


@dataclass(frozen=True)
class TraderOrder:
    trader_id: str
    symbol: str
    delta: Decimal  # signed shares, never 0


@dataclass(frozen=True)
class NetOrder:
    symbol: str
    side: Side
    quantity: Decimal  # > 0


@dataclass(frozen=True)
class Skipped:
    """A trader's symbol that was not sized because it has no price on the decision day."""

    trader_id: str
    symbol: str


@dataclass(frozen=True)
class Plan:
    trader_orders: tuple[TraderOrder, ...]  # sorted by (symbol, trader id)
    net_orders: tuple[NetOrder, ...]  # sells first, then buys, each by symbol
    crossed: Mapping[str, Decimal]  # symbol -> shares matched internally
    skipped: tuple[Skipped, ...]


def net_orders(trader_orders: Sequence[TraderOrder], skipped: Sequence[Skipped] = ()) -> Plan:
    """Net per-trader orders into at most one order per symbol."""
    seen: set[tuple[str, str]] = set()
    for o in trader_orders:
        name = f"delta of {o.trader_id} in {o.symbol}"
        if (o.trader_id, o.symbol) in seen:
            raise ValueError(f"duplicate order of {o.trader_id} in {o.symbol}")
        seen.add((o.trader_id, o.symbol))
        if not isinstance(o.delta, Decimal) or not o.delta.is_finite() or o.delta == 0:
            raise ValueError(f"{name} must be a finite, nonzero Decimal, got {o.delta!r}")
        _check_integral(name, o.delta)
    orders = sorted(trader_orders, key=lambda o: (o.symbol, o.trader_id))

    buys: dict[str, Decimal] = {}
    sells: dict[str, Decimal] = {}
    for o in orders:
        side = buys if o.delta > 0 else sells
        side[o.symbol] = side.get(o.symbol, _ZERO) + abs(o.delta)
    net_sells: list[NetOrder] = []
    net_buys: list[NetOrder] = []
    crossed: dict[str, Decimal] = {}
    for symbol in sorted(set(buys) | set(sells)):
        b, s = buys.get(symbol, _ZERO), sells.get(symbol, _ZERO)
        crossed[symbol] = min(b, s)
        if b > s:
            net_buys.append(NetOrder(symbol, Side.BUY, b - s))
        elif s > b:
            net_sells.append(NetOrder(symbol, Side.SELL, s - b))
    return Plan(
        tuple(orders),
        tuple(net_sells + net_buys),
        MappingProxyType(crossed),
        tuple(skipped),
    )


def plan_orders(
    traders: Sequence[TraderInput],
    prices: Mapping[str, Decimal],
    fx: Mapping[str, Decimal],
) -> Plan:
    ids = [t.trader_id for t in traders]
    if len(set(ids)) != len(ids):
        raise ValueError("trader ids must be unique")
    for symbol, price in prices.items():
        _check_money(f"price of {symbol}", price, positive=True)
        if symbol not in fx:
            raise ValueError(f"no FX rate for {symbol}")
        _check_money(f"fx of {symbol}", fx[symbol], positive=True)

    orders: list[TraderOrder] = []
    skipped: list[Skipped] = []
    for t in traders:
        for symbol in sorted(set(t.holdings) | set(t.target.weights)):
            held = t.holdings.get(symbol, _ZERO)
            weight = t.target.weights.get(symbol, _ZERO)
            if symbol not in prices:
                if held > 0 or weight > 0:
                    skipped.append(Skipped(t.trader_id, symbol))
                continue
            rate = fx[symbol]
            with localcontext(Context(prec=28)):
                want = (weight * t.budget_sek / (prices[symbol] * rate)).to_integral_value(
                    ROUND_FLOOR
                )
            if want != held:
                orders.append(TraderOrder(t.trader_id, symbol, want - held))
    return net_orders(orders, skipped)
