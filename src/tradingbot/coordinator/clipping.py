"""Split the traders' orders when the order cap clips a net sell (rule 8, pure)."""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal

from tradingbot.coordinator.attribution import largest_remainder
from tradingbot.coordinator.plan import Plan, TraderOrder
from tradingbot.domain.side import Side


def hold_back(
    plan: Plan, clipped: Mapping[str, Decimal]
) -> tuple[tuple[TraderOrder, ...], tuple[TraderOrder, ...]]:
    """Today's orders and the held-back rest of the sellers, in plan order; no zero deltas.

    `clipped` maps a net-sell symbol to the market shares approved for today. Its sellers
    share crossed + clipped by largest remainder, so today's orders net to exactly `clipped`.
    Buys and other symbols are today's in full.
    """
    net = {n.symbol: n.quantity for n in plan.net_orders if n.side is Side.SELL}
    parts: dict[tuple[str, str], int] = {}
    for symbol, quantity in clipped.items():
        if symbol not in net:
            raise ValueError(f"{symbol}: only a net sell can be clipped")
        if not 0 < quantity <= net[symbol] or quantity != quantity.to_integral_value():
            raise ValueError(f"{symbol}: cannot clip a net sell of {net[symbol]} to {quantity}")
        sells = {
            o.trader_id: -int(o.delta)
            for o in plan.trader_orders
            if o.symbol == symbol and o.delta < 0
        }
        sold = largest_remainder(int(plan.crossed[symbol]) + int(quantity), sells)
        parts |= {(tid, symbol): q for tid, q in sold.items()}
    today: list[TraderOrder] = []
    held: list[TraderOrder] = []
    for o in plan.trader_orders:
        part = parts.get((o.trader_id, o.symbol))
        now = o.delta if part is None else Decimal(-part)
        for out, delta in ((today, now), (held, o.delta - now)):
            if delta:
                out.append(replace(o, delta=delta))
    return tuple(today), tuple(held)
