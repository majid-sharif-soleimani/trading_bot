"""Fill-session pieces of the multi-trader engine: per-trader parts, notes, buy totals."""

from collections.abc import Iterable, Iterator, Mapping
from datetime import date
from decimal import Context, Decimal, localcontext

from tradingbot.backtest.costs import FillCosts
from tradingbot.backtest.engine import NoteReason, OrderNote
from tradingbot.backtest.multi_types import FillKind, FundedBuys, TraderFillPart, TraderNote
from tradingbot.coordinator import (
    Execution,
    Funding,
    Plan,
    Reduction,
    TraderOrder,
    TraderPart,
    attribute,
    split_internal,
    split_market,
)
from tradingbot.domain.side import Side

_ZERO = Decimal(0)


def trader_parts(
    day: date,
    plan: Plan,
    costs: Mapping[str, FillCosts],
    opens: Mapping[str, Decimal],
    quotes: Mapping[str, Decimal],
    currencies: Mapping[str, str],
) -> list[TraderFillPart]:
    """Attribute the executed market orders (`costs`) and the internal crosses, cent-exact.

    Market parts come first, in execution order, like SimBroker's own bookings.
    """
    executions = {
        s: Execution(opens[s], k.quantity, k.fill_price, k.commission, k.fx_fee)
        if (k := costs.get(s)) is not None
        else Execution(opens[s])
        for s in plan.crossed
    }
    fills = attribute(plan, executions)
    out: list[TraderFillPart] = []

    def add(symbol: str, kind: FillKind, parts: Iterable[TraderPart], price: Decimal) -> None:
        for p in parts:
            ccy, rate = currencies[symbol], quotes[symbol]
            out.append(TraderFillPart(day, symbol, kind, p, price, ccy, rate))

    for s, k in costs.items():
        market = {
            f.trader_id: f.market_quantity for f in fills if f.symbol == s and f.market_quantity
        }
        parts = split_market(
            k.side,
            market,
            notional=k.notional,
            commission=k.commission,
            sek_equiv=k.sek_equiv,
            fx_fee_sek=k.fx_fee,
            currency=k.currency,
        )
        add(s, "market", parts, k.fill_price)
    for s in (s for s, crossed in plan.crossed.items() if crossed):
        buyers, sellers = (
            {
                f.trader_id: f.internal_quantity
                for f in fills
                if f.symbol == s and f.side is side and f.internal_quantity
            }
            for side in (Side.BUY, Side.SELL)
        )
        parts = split_internal(
            buyers,
            sellers,
            open_price=opens[s],
            fx_rate_sek=quotes[s],
            currency=currencies[s],
        )
        add(s, "internal", parts, opens[s])
    return out


def order_note(
    day: date, order: TraderOrder, reason: NoteReason, filled: Decimal = _ZERO
) -> TraderNote:
    side = Side.BUY if order.delta > 0 else Side.SELL
    note = OrderNote(day, order.symbol, side, abs(order.delta), reason)
    return TraderNote(order.trader_id, note, abs(filled))


def unfilled_notes(
    day: date,
    orders: Iterable[TraderOrder],
    funding: Funding,
    *,
    blocked: frozenset[str],
    no_bar: frozenset[str],
    dropped_by_risk: frozenset[str],
) -> Iterator[TraderNote]:
    """Orders blocked, dropped without a bar, or reduced (not the deferred ones)."""

    def drop(symbol: str) -> NoteReason:
        by_risk = symbol in dropped_by_risk
        return NoteReason.DROPPED_BY_RISK if by_risk else NoteReason.DROPPED_AFTER_SPLIT

    def reduction(r: Reduction) -> NoteReason:
        if r.symbol in funding.dropped:
            return drop(r.symbol)
        if r.requested > 0:
            return NoteReason.REDUCED_FOR_CASH if r.funded else NoteReason.SKIPPED_NO_CASH
        if r.symbol in funding.no_proceeds:
            return NoteReason.NO_PROCEEDS_ALERT
        return NoteReason.REDUCED_COUNTERPARTY

    for o in orders:
        if o.symbol in blocked:
            yield order_note(day, o, NoteReason.BLOCKED_BY_RISK)
        elif o.symbol in funding.dropped and o.symbol in no_bar:
            yield order_note(day, o, drop(o.symbol))
    for r in funding.reductions:
        order = TraderOrder(r.trader_id, r.symbol, r.requested)
        yield order_note(day, order, reduction(r), r.funded)


def add_buys(
    totals: dict[str, FundedBuys],
    orders: Iterable[TraderOrder],
    funding: Funding,
    *,
    excluded: frozenset[str],
    opens: Mapping[str, Decimal],
    quotes: Mapping[str, Decimal],
) -> None:
    """Add the session's requested and funded buy notional to `totals`."""
    funded = {(o.trader_id, o.symbol): o.delta for o in funding.plan.trader_orders}
    with localcontext(Context(prec=28)):
        for o in orders:
            if o.delta < 0 or o.symbol in excluded:
                continue
            price = opens[o.symbol] * quotes[o.symbol]
            got, old = funded.get((o.trader_id, o.symbol), _ZERO), totals[o.trader_id]
            totals[o.trader_id] = FundedBuys(
                old.requested + o.delta * price, old.funded + got * price
            )
