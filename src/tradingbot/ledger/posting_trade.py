"""Trade posting rules: fills (average cost, optional SEK conversion) and splits.

Pure functions on top of `tradingbot.ledger.posting` (no DB, no clock), keyword-only arguments.
The caller passes the position state in and gets the new state back, so fills chain. Long only.
Amounts are HALF_UP to 0.01, quantities have at most 8 decimals, everything must be finite.

Commission is expensed, not capitalised into the cost basis (management view; the tax view of an
ISK needs no basis). One rate per currency per entry means the position line is valued at the
day's rate, so the position's SEK value is not historical SEK cost.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Context, Decimal
from typing import Any, Literal, NamedTuple

from tradingbot.ledger.posting import (
    CENT,
    SEK,
    AccountKey,
    EntryDraft,
    EventDraft,
    Leg,
    Posting,
    build_entry,
    finite,
    max_places,
    merge_legs,
    positive_amount,
    rate_for,
    round2,
    rounded_amount,
)
from tradingbot.ledger.posting_cash import fx_conversion_entry


def plain(value: Decimal) -> str:
    """Canonical string: fixed-point, no trailing zeros, no exponent."""
    return format(value.normalize(), "f")


Side = Literal["buy", "sell"]
ZERO = Decimal(0)


@dataclass(frozen=True)
class PositionState:
    """Held quantity and cost basis in the instrument currency.

    Strict: quantity >= 0, basis >= 0, and basis == 0 exactly when quantity == 0.
    """

    quantity: Decimal = ZERO
    cost_basis: Decimal = ZERO

    def __post_init__(self) -> None:
        q, b = self.quantity, self.cost_basis
        if not (q.is_finite() and b.is_finite()) or q < 0 or b < 0:
            raise ValueError(f"position needs finite quantity and basis >= 0 ({q}, {b})")
        if not max_places(q, 8) or not max_places(b, 2):
            raise ValueError(f"position quantity <= 8 and basis <= 2 decimals ({q}, {b})")
        if (q == 0) != (b == 0):
            raise ValueError(f"position basis must be zero exactly when quantity is ({q}, {b})")
        object.__setattr__(self, "quantity", q.normalize() if q else ZERO)
        object.__setattr__(self, "cost_basis", round2(b))

    def payload(self) -> dict[str, str]:
        return {"quantity": plain(self.quantity), "cost_basis": str(self.cost_basis)}


@dataclass(frozen=True)
class Conversion:
    """SEK <-> instrument currency conversion done for a fill (the fee is in SEK)."""

    sek_amount: Decimal
    foreign_amount: Decimal
    fee_sek: Decimal | None = None


class Applied(NamedTuple):
    posting: Posting
    position: PositionState


def _quantity(value: Decimal, what: str) -> Decimal:
    if not finite(value, what) > 0 or not max_places(value, 8):
        raise ValueError(f"{what} must be positive with <= 8 decimals ({value})")
    return value


def _removed_basis(pos: PositionState, qty: Decimal) -> Decimal:
    """Average cost of `qty` of the position: the whole basis when all is sold."""
    if qty > pos.quantity:
        raise ValueError(f"cannot remove {qty}, only {pos.quantity} held")
    if qty == pos.quantity:
        return pos.cost_basis
    removed = round2(pos.cost_basis * qty / pos.quantity)
    if removed == pos.cost_basis:
        raise ValueError(
            f"partial removal would leave zero basis on {plain(pos.quantity - qty)} shares"
        )
    return removed


def _sale_legs(
    trader_id: str,
    instrument_id: int,
    ccy: str,
    qty: Decimal,
    proceeds: Decimal,
    basis: Decimal,
    commission: Decimal = ZERO,
) -> list[Leg]:
    """position -basis (-qty), cash +(proceeds - commission), commissions +commission and
    realized_pnl -(proceeds - basis); callers merge to drop zero lines."""
    key = AccountKey(trader_id, "position", ccy, instrument_id)
    return [
        Leg(key, -basis, -qty),
        Leg(AccountKey(trader_id, "cash", ccy), proceeds - commission),
        Leg(AccountKey(trader_id, "commissions", ccy), commission),
        Leg(AccountKey(trader_id, "realized_pnl", ccy), -(proceeds - basis)),
    ]


def post_fill(
    *,
    trader_id: str,
    instrument_id: int,
    side: Side,
    quantity: Decimal,
    price: Decimal,
    notional: Decimal,
    commission: Decimal = ZERO,
    currency: str,
    fx_rate_sek: Decimal | None,
    position: PositionState,
    day: date,
    source: str,
    broker_id: str | None = None,
    conversion: Conversion | None = None,
) -> Applied:
    """Fill of `quantity` at notional N with commission K (average cost).

    BUY: position(instrument) +N (+q), commissions +K, cash -(N+K).
    SELL: position -B (-q) with B the average cost removed, cash +(N-K), commissions +K,
    realized_pnl -(N-B). Zero lines are left out. An optional `conversion` adds a second entry
    exactly like an FX conversion (BUY sells SEK, SELL buys SEK) with the fee in `fx_costs`.
    """
    if side not in ("buy", "sell"):
        raise ValueError(f"side must be 'buy' or 'sell' ({side!r})")
    q = _quantity(quantity, "fill quantity")
    if not finite(price, "fill price") > 0:
        raise ValueError(f"fill price must be positive ({price})")
    n = positive_amount(notional, "fill notional")
    k = rounded_amount(commission, "fill commission")
    if k < 0:
        raise ValueError(f"fill commission must be >= 0 ({commission})")
    rate = rate_for(currency, fx_rate_sek, "fill")
    if conversion is not None and currency == SEK:
        raise ValueError("a SEK instrument takes no conversion")
    if abs(n - round2(price * q)) > CENT:
        raise ValueError(f"fill notional {n} differs from price x quantity {round2(price * q)}")
    if conversion is not None:
        expected = n + k if side == "buy" else n - k
        if round2(conversion.foreign_amount) != expected:
            raise ValueError(
                f"conversion foreign amount {conversion.foreign_amount} must be {expected}"
            )
    key = AccountKey(trader_id, "position", currency, instrument_id)
    cash = AccountKey(trader_id, "cash", currency)
    if side == "buy":
        after = PositionState(position.quantity + q, position.cost_basis + n)
        legs = [Leg(key, n, q), Leg(AccountKey(trader_id, "commissions", currency), k)]
        legs.append(Leg(cash, -(n + k)))
    else:
        basis = _removed_basis(position, q)
        after = PositionState(position.quantity - q, position.cost_basis - basis)
        legs = _sale_legs(trader_id, instrument_id, currency, q, n, basis, k)
    desc = f"{side.capitalize()} {plain(q)} of instrument {instrument_id}: {n} {currency}"
    entries: list[EntryDraft] = [build_entry(day, desc, merge_legs(legs), {currency: rate})]
    payload: dict[str, Any] = {
        "trader_id": trader_id,
        "instrument_id": instrument_id,
        "side": side,
        "quantity": plain(q),
        "price": str(price),
        "notional": str(n),
        "commission": str(k),
        "currency": currency,
        "fx_rate_sek": str(rate),
        "position_after": after.payload(),
    }
    if conversion is not None:
        sek, foreign = conversion.sek_amount, conversion.foreign_amount
        sell_amt, sell_ccy, buy_amt, buy_ccy = (
            (sek, SEK, foreign, currency) if side == "buy" else (foreign, currency, sek, SEK)
        )
        entry2, payload["conversion"] = fx_conversion_entry(
            trader_id=trader_id,
            sell_amount=sell_amt,
            sell_currency=sell_ccy,
            buy_amount=buy_amt,
            buy_currency=buy_ccy,
            rates={currency: rate},
            day=day,
            fee_sek=conversion.fee_sek,
        )
        entries.append(entry2)
    event = EventDraft("fill", day, source, payload, broker_id)
    return Applied(Posting(event, tuple(entries)), after)


def post_split(
    *,
    trader_id: str,
    instrument_id: int,
    numerator: int,
    denominator: int,
    currency: str,
    fx_rate_sek: Decimal | None,
    position: PositionState,
    day: date,
    source: str,
    broker_id: str | None = None,
    cash_in_lieu: Decimal | None = None,
) -> Applied:
    """Split (n new shares per d old; n < d is a reverse split), basis unchanged.

    Entry 1 closes the old lot and opens the new one on the position account: -basis (-Q) and
    +basis (+Q'), which nets to amount 0 and quantity Q' - Q (an entry needs two lines, and a
    one-line zero-amount entry is impossible). Entry 2, only when a fraction F = Q' - floor(Q')
    is left, sells F for `cash_in_lieu` L like a sale: position -B_f (-F), cash +L,
    realized_pnl -(L-B_f). L is required exactly when F > 0. A 1:1 ratio is rejected.
    """
    if not (
        type(numerator) is int
        and type(denominator) is int
        and numerator > 0
        and denominator > 0
        and numerator != denominator
    ):
        raise ValueError(f"bad split ratio {numerator}:{denominator}")
    if position.quantity == 0:
        raise ValueError("cannot split an empty position")
    rate = rate_for(currency, fx_rate_sek, "split")
    old = position.quantity
    new = Context(prec=60).divide(old * numerator, denominator)
    if not max_places(new.normalize(), 8) or new * denominator != old * numerator:
        raise ValueError(f"split gives {new} shares, not exact within 8 decimals")
    fraction = new - new.to_integral_value(rounding=ROUND_FLOOR)
    lieu = None if cash_in_lieu is None else positive_amount(cash_in_lieu, "cash in lieu")
    if (fraction > 0) != (lieu is not None):
        raise ValueError(f"cash in lieu is required exactly when a fraction remains ({fraction})")
    key = AccountKey(trader_id, "position", currency, instrument_id)
    basis = position.cost_basis
    split_legs = [Leg(key, -basis, -old), Leg(key, basis, new)]
    desc = (
        f"Split {numerator}:{denominator} instrument {instrument_id}: {plain(old)} -> {plain(new)}"
    )
    entries = [build_entry(day, desc, split_legs, {currency: rate})]
    after = PositionState(new, basis)
    if lieu is not None:
        removed = _removed_basis(PositionState(new, basis), fraction)
        legs = merge_legs(_sale_legs(trader_id, instrument_id, currency, fraction, lieu, removed))
        desc2 = (
            f"Cash in lieu {lieu} {currency} for {plain(fraction)} of instrument {instrument_id}"
        )
        entries.append(build_entry(day, desc2, legs, {currency: rate}))
        after = PositionState(new - fraction, basis - removed)
    payload: dict[str, Any] = {
        "trader_id": trader_id,
        "instrument_id": instrument_id,
        "numerator": numerator,
        "denominator": denominator,
        "quantity_before": plain(old),
        "quantity_after": plain(after.quantity),
        "fraction": plain(fraction),
        "cash_in_lieu": None if lieu is None else str(lieu),
        "currency": currency,
        "fx_rate_sek": str(rate),
        "position_after": after.payload(),
    }
    return Applied(
        Posting(EventDraft("split", day, source, payload, broker_id), tuple(entries)), after
    )
