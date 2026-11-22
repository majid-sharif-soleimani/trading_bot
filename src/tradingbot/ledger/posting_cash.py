"""Cash and FX posting rules: commission, side cost, dividend, withholding tax, FX conversion.

Pure functions on top of the core in `tradingbot.ledger.posting` (no DB, no clock). Every amount
is checked finite, rounded HALF_UP to 0.01 and then used; foreign-currency postings take the
day's SEK fixing for that currency, SEK takes none (or 1). Each returns one event and one entry
dated on the event date. Fills and splits live elsewhere.

Postings from replayable or broker sources must pass `broker_id`: the unique index on events
covers non-null broker ids only, so a missing id lets a replay book the same event twice.
"""

from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any

from tradingbot.ledger.posting import (
    SEK,
    AccountKey,
    EventDraft,
    Leg,
    Posting,
    _finite,
    build_entry,
    round2,
)


def _rate(currency: str, fx_rate_sek: Decimal | None, what: str) -> Decimal:
    """Validated SEK rate for `currency` (1 for SEK)."""
    if currency == SEK:
        if fx_rate_sek is not None and (not fx_rate_sek.is_finite() or fx_rate_sek != 1):
            raise ValueError(f"{what}: SEK takes no fx rate or 1 ({fx_rate_sek})")
        return Decimal(1)
    if fx_rate_sek is None:
        raise ValueError(f"{what}: no fx rate given for {currency}")
    if not fx_rate_sek.is_finite() or fx_rate_sek <= 0:
        raise ValueError(f"{what}: fx rate for {currency} must be positive ({fx_rate_sek})")
    return fx_rate_sek


def _amount(value: Decimal, what: str) -> Decimal:
    return round2(_finite(value, what))


def _positive(value: Decimal, what: str) -> Decimal:
    x = _amount(value, what)
    if x <= 0:
        raise ValueError(f"{what} must be positive ({value})")
    return x


def _merge(legs: list[Leg]) -> list[Leg]:
    """One leg per account, in order of first appearance; legs that cancel out are dropped."""
    totals: dict[AccountKey, Decimal] = {}
    for leg in legs:
        totals[leg.account] = totals.get(leg.account, Decimal(0)) + leg.amount
    return [Leg(acc, amt) for acc, amt in totals.items() if amt != 0]


def _pair(
    event_type: str,
    debit_kind: str,
    trader_id: str,
    x: Decimal,
    currency: str,
    rate: Decimal,
    day: date,
    source: str,
    broker_id: str | None,
    description: str,
    extra: Mapping[str, Any] | None = None,
) -> Posting:
    """`debit_kind`(C) +x, cash(C) -x (x is signed and already rounded)."""
    payload = {"trader_id": trader_id, **(extra or {}), "amount": str(x), "currency": currency}
    payload["fx_rate_sek"] = str(rate)
    legs = [
        Leg(AccountKey(trader_id, debit_kind, currency), x),
        Leg(AccountKey(trader_id, "cash", currency), -x),
    ]
    entry = build_entry(day, description, legs, {currency: rate})
    return Posting(EventDraft(event_type, day, source, payload, broker_id), (entry,))


def post_commission(
    trader_id: str,
    amount: Decimal,
    currency: str,
    fx_rate_sek: Decimal | None,
    day: date,
    source: str,
    broker_id: str | None = None,
) -> Posting:
    """Standalone commission: commissions(C) +X, cash(C) -X."""
    x = _positive(amount, "commission amount")
    rate = _rate(currency, fx_rate_sek, "commission")
    desc = f"Commission {x} {currency}"
    return _pair(
        "commission", "commissions", trader_id, x, currency, rate, day, source, broker_id, desc
    )


def post_side_cost(
    trader_id: str,
    amount: Decimal,
    currency: str,
    fx_rate_sek: Decimal | None,
    day: date,
    source: str,
    label: str,
    broker_id: str | None = None,
) -> Posting:
    """Side cost (data, LLM API, ...): side_costs(C) +X, cash(C) -X; `label` names the cost."""
    if not label.strip():
        raise ValueError("side cost needs a label")
    x = _positive(amount, "side cost amount")
    rate = _rate(currency, fx_rate_sek, "side cost")
    desc = f"Side cost {label}: {x} {currency}"
    extra = {"label": label}
    return _pair(
        "side_cost", "side_costs", trader_id, x, currency, rate, day, source, broker_id, desc, extra
    )


def post_withholding_tax(
    trader_id: str,
    instrument_id: int,
    amount: Decimal,
    currency: str,
    fx_rate_sek: Decimal | None,
    day: date,
    source: str,
    broker_id: str | None = None,
) -> Posting:
    """Withholding tax reported apart from its dividend: withholding_tax(C) +X, cash(C) -X.

    A negative amount is a refund (reclaim) and gives the same lines with opposite signs.
    """
    x = _amount(amount, "withholding tax amount")
    if x == 0:
        raise ValueError(f"withholding tax amount must be non-zero ({amount})")
    rate = _rate(currency, fx_rate_sek, "withholding tax")
    desc = f"Withholding tax {x} {currency} instrument {instrument_id}"
    extra = {"instrument_id": instrument_id}
    return _pair(
        "withholding_tax",
        "withholding_tax",
        trader_id,
        x,
        currency,
        rate,
        day,
        source,
        broker_id,
        desc,
        extra,
    )


def post_dividend(
    trader_id: str,
    instrument_id: int,
    gross: Decimal,
    withholding: Decimal,
    currency: str,
    fx_rate_sek: Decimal | None,
    day: date,
    source: str,
    broker_id: str | None = None,
) -> Posting:
    """Dividend in the instrument currency: dividends -G, withholding_tax +W, cash +(G-W).

    The withholding line is left out when W is zero; 0 <= W < G after rounding.
    """
    g = _positive(gross, "dividend gross")
    w = _amount(withholding, "dividend withholding")
    if not 0 <= w < g:
        raise ValueError(f"dividend withholding {w} must be >= 0 and below gross {g}")
    rate = _rate(currency, fx_rate_sek, "dividend")
    legs = [Leg(AccountKey(trader_id, "dividends", currency), -g)]
    if w:
        legs.append(Leg(AccountKey(trader_id, "withholding_tax", currency), w))
    legs.append(Leg(AccountKey(trader_id, "cash", currency), g - w))
    payload = {
        "trader_id": trader_id,
        "instrument_id": instrument_id,
        "gross": str(g),
        "withholding": str(w),
        "net": str(g - w),
        "currency": currency,
        "fx_rate_sek": str(rate),
    }
    desc = f"Dividend {g} {currency} instrument {instrument_id}"
    entry = build_entry(day, desc, legs, {currency: rate})
    return Posting(EventDraft("dividend", day, source, payload, broker_id), (entry,))


def _executed_rate(sell: Decimal, buy: Decimal) -> Decimal:
    """Units of sell currency per 1 buy currency, HALF_UP to 10 decimals (local context)."""
    ctx = Context(prec=40, rounding=ROUND_HALF_UP)
    return ctx.divide(sell, buy).quantize(Decimal("1E-10"), context=ctx)


def post_fx_conversion(
    trader_id: str,
    sell_amount: Decimal,
    sell_currency: str,
    buy_amount: Decimal,
    buy_currency: str,
    rates: Mapping[str, Decimal],
    day: date,
    source: str,
    fee_sek: Decimal | None = None,
    broker_id: str | None = None,
) -> Posting:
    """A of X given, B of Y received, through `fx_exchange`; `rates` holds each non-SEK fixing.

    Lines: cash(X) -A, fx_exchange(X) +A, fx_exchange(Y) -B, cash(Y) +B, then with
    d = round2(A * rX) - round2(B * rY): fx_result(SEK) +d, fx_exchange(SEK) -d (omitted when
    d == 0). An optional fee adds fx_costs(SEK) +F, cash(SEK) -F. Legs on the same account are
    always merged into one line at the account's first position (so the fee joins cash SEK when
    X or Y is SEK). `fee_sek` None means no fee; a fee that rounds to 0 or below is rejected.
    The fx_exchange accounts then net to zero in SEK; fx_result (debit = loss)
    holds the executed-vs-fixing difference.
    """
    if sell_currency == buy_currency:
        raise ValueError(
            f"fx conversion needs two currencies, got the same currency {sell_currency}"
        )
    a = _positive(sell_amount, "fx sell amount")
    b = _positive(buy_amount, "fx buy amount")
    r_x = _rate(sell_currency, rates.get(sell_currency), "fx conversion")
    r_y = _rate(buy_currency, rates.get(buy_currency), "fx conversion")
    d = round2(a * r_x) - round2(b * r_y)

    def key(kind: str, ccy: str) -> AccountKey:
        return AccountKey(trader_id, kind, ccy)

    # When d == 0 the fx_result and fx_exchange(SEK) legs are zero and `_merge` drops them.
    legs = [
        Leg(key("cash", sell_currency), -a),
        Leg(key("fx_exchange", sell_currency), a),
        Leg(key("fx_exchange", buy_currency), -b),
        Leg(key("cash", buy_currency), b),
        Leg(key("fx_result", SEK), d),
        Leg(key("fx_exchange", SEK), -d),
    ]
    used = {sell_currency: r_x, buy_currency: r_y}
    payload: dict[str, Any] = {
        "trader_id": trader_id,
        "sell_amount": str(a),
        "sell_currency": sell_currency,
        "buy_amount": str(b),
        "buy_currency": buy_currency,
        "executed_rate_sell_per_buy": str(_executed_rate(a, b)),
        "rates": {c: str(r) for c, r in used.items() if c != SEK},
        "fx_result_sek": str(d),
    }
    if fee_sek is not None:
        f = _positive(fee_sek, "fx fee")
        legs += [Leg(key("fx_costs", SEK), f), Leg(key("cash", SEK), -f)]
        payload["fee_sek"] = str(f)
    desc = f"FX {a} {sell_currency} -> {b} {buy_currency}"
    entry = build_entry(day, desc, _merge(legs), used)
    return Posting(EventDraft("fx_conversion", day, source, payload, broker_id), (entry,))
