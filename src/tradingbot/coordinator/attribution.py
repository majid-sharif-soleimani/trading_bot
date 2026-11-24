"""Attribute an executed net order back to the traders that placed it.

Per symbol: the small side trades only internally (at the reference price, no
costs); the large side receives crossed + executed shares, split pro rata; costs
follow the market shares. All splits use largest remainder on integers.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from tradingbot.coordinator.plan import Plan
from tradingbot.domain.side import Side

_ZERO = Decimal(0)
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class Execution:
    """Result of the one market order of a symbol (E = 0 if cancelled or fully netted)."""

    reference_price: Decimal  # raw open at the fill session, internal crosses trade here
    executed_quantity: Decimal = _ZERO
    fill_price: Decimal | None = None
    commission: Decimal = _ZERO  # instrument currency
    fx_fee_sek: Decimal = _ZERO

    def __post_init__(self) -> None:
        for name in ("reference_price", "executed_quantity", "commission", "fx_fee_sek"):
            v = getattr(self, name)
            if not isinstance(v, Decimal) or not v.is_finite():
                raise ValueError(f"{name} must be a finite Decimal, got {v!r}")
        if self.reference_price <= 0:
            raise ValueError(f"reference_price must be > 0, got {self.reference_price}")
        qty = self.executed_quantity
        if qty < 0 or qty != qty.to_integral_value():
            raise ValueError(f"executed_quantity must be a whole number >= 0, got {qty}")
        if self.commission < 0 or self.fx_fee_sek < 0:
            raise ValueError("commission and fx_fee_sek must be >= 0")
        if qty == 0:
            if self.commission or self.fx_fee_sek or self.fill_price is not None:
                raise ValueError("fill_price and costs must be absent when nothing executed")
        elif (
            not isinstance(self.fill_price, Decimal)
            or not self.fill_price.is_finite()
            or self.fill_price <= 0
        ):
            raise ValueError("fill_price must be a Decimal > 0 when shares executed")


@dataclass(frozen=True)
class TraderFill:
    trader_id: str
    symbol: str
    side: Side
    internal_quantity: Decimal
    market_quantity: Decimal
    reference_price: Decimal
    fill_price: Decimal | None
    commission: Decimal
    fx_fee_sek: Decimal


def largest_remainder(
    total: int, weights: Mapping[str, int], *, capped: bool = True
) -> dict[str, int]:
    """Split `total` units pro rata to `weights`; floor, then largest remainders, ties by id.

    With `capped` (share splits) total must not exceed the weight sum, so no part exceeds
    its weight; cost splits (cents) are uncapped.
    """
    w_sum = sum(weights.values())
    if total < 0 or w_sum <= 0 or (capped and total > w_sum):
        raise ValueError(f"cannot split {total} over weights summing to {w_sum}")
    parts = {k: total * w // w_sum for k, w in weights.items()}
    rest = total - sum(parts.values())
    order = sorted(weights, key=lambda k: (-(total * weights[k] % w_sum), k))
    for k in order[:rest]:
        parts[k] += 1
    return parts


def to_cents(name: str, value: Decimal) -> int:
    if not value.is_finite() or value < 0 or value != value.quantize(_CENT):
        raise ValueError(f"{name} must be a non-negative amount in whole cents, got {value}")
    return int(value / _CENT)


def attribute(plan: Plan, executions: Mapping[str, Execution]) -> list[TraderFill]:
    net = {n.symbol: n for n in plan.net_orders}
    by_symbol: dict[str, dict[str, Decimal]] = {}
    for o in plan.trader_orders:
        by_symbol.setdefault(o.symbol, {})[o.trader_id] = o.delta
    unknown = sorted(set(executions) - set(by_symbol))
    if unknown:
        raise ValueError(f"executions for symbols with no trader orders: {unknown}")
    fills: list[TraderFill] = []
    for symbol in sorted(by_symbol):
        if symbol not in executions:
            raise ValueError(f"no execution for {symbol}; defer the whole symbol")
        fills.extend(
            _attribute_symbol(
                symbol,
                by_symbol[symbol],
                int(plan.crossed[symbol]),
                net[symbol].side if symbol in net else None,
                int(net[symbol].quantity) if symbol in net else 0,
                executions[symbol],
            )
        )
    return fills


def _attribute_symbol(
    symbol: str,
    deltas: Mapping[str, Decimal],
    crossed: int,
    large: Side | None,
    net_qty: int,
    ex: Execution,
) -> list[TraderFill]:
    executed = ex.executed_quantity
    if not 0 <= executed <= net_qty:
        raise ValueError(f"executed quantity of {symbol} must be an integer in [0, {net_qty}]")
    e = int(executed)
    commission = to_cents(f"commission of {symbol}", ex.commission)
    fee = to_cents(f"fx fee of {symbol}", ex.fx_fee_sek)

    internal: dict[str, int] = {}
    market: dict[str, int] = {}
    side_of: dict[str, Side] = {}
    large_deltas: dict[str, int] = {}
    for tid, d in deltas.items():
        side = Side.BUY if d > 0 else Side.SELL
        side_of[tid] = side
        if large is not None and side is large:
            large_deltas[tid] = int(abs(d))
        else:  # small side (or both sides of a fully netted symbol)
            internal[tid], market[tid] = int(abs(d)), 0
    if large_deltas:
        alloc = largest_remainder(crossed + e, large_deltas)
        internal_large = largest_remainder(crossed, alloc) if crossed else dict.fromkeys(alloc, 0)
        for tid, a in alloc.items():
            internal[tid], market[tid] = internal_large[tid], a - internal_large[tid]
    market_pos = {t: m for t, m in market.items() if m > 0}
    comm_parts = largest_remainder(commission, market_pos, capped=False) if market_pos else {}
    fee_parts = largest_remainder(fee, market_pos, capped=False) if market_pos else {}

    # Invariants: internal buys == internal sells == crossed; market sums to E.
    for side in (Side.BUY, Side.SELL):
        if sum(q for t, q in internal.items() if side_of[t] is side) != crossed:
            raise RuntimeError(f"{symbol}: internal {side.value} quantity differs from crossed")
    if sum(market.values()) != e:
        raise RuntimeError(f"{symbol}: market quantities do not sum to the executed quantity")
    if sum(comm_parts.values()) != commission or sum(fee_parts.values()) != fee:
        raise RuntimeError(f"{symbol}: allocated costs do not sum to the order costs")

    out: list[TraderFill] = []
    for tid in sorted(deltas):
        i, m = internal[tid], market[tid]
        if i + m > abs(deltas[tid]):
            raise RuntimeError(f"{symbol}: {tid} allocated more than its delta")
        if i + m == 0:
            continue
        out.append(
            TraderFill(
                trader_id=tid,
                symbol=symbol,
                side=side_of[tid],
                internal_quantity=Decimal(i),
                market_quantity=Decimal(m),
                reference_price=ex.reference_price,
                fill_price=ex.fill_price if m else None,
                commission=Decimal(comm_parts.get(tid, 0)) * _CENT,
                fx_fee_sek=Decimal(fee_parts.get(tid, 0)) * _CENT,
            )
        )
    return out
