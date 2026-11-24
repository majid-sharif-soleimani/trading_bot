"""Cent-exact splits of one symbol's fill into per-trader postings.

All splits use largest remainder on integer cents, ties by trader id, so the parts sum
exactly to the order totals. No ledger import: `TraderPart` carries plain values for
`post_fill` and, for foreign instruments, `Conversion(sek, foreign, fx_fee_sek)`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext

from tradingbot.coordinator.attribution import largest_remainder, to_cents
from tradingbot.domain.side import Side

_CENT = Decimal("0.01")


class NoAmountError(ValueError):
    """A trader's part would have no notional, net or SEK amount."""


@dataclass(frozen=True)
class TraderPart:
    """One trader's part of a market fill or an internal cross."""

    trader_id: str
    side: Side
    quantity: Decimal
    notional: Decimal  # N_i, instrument currency
    commission: Decimal  # K_i, instrument currency
    foreign: Decimal  # C_i = N_i + K_i for BUY, N_i - K_i for SELL
    sek: Decimal  # S_i; equals C_i for SEK instruments
    fx_fee_sek: Decimal | None  # F_i, None when 0.00


def _weights(quantities: Mapping[str, Decimal]) -> dict[str, int]:
    for tid, q in quantities.items():
        if not q.is_finite() or q <= 0 or q != q.to_integral_value():
            raise ValueError(f"quantity of {tid} must be a whole number > 0, got {q}")
    if not quantities:
        raise ValueError("nothing to split")
    return {tid: int(q) for tid, q in quantities.items()}


def _parts(
    side: Side, shares: Mapping[str, int], n_cents: int, k_cents: int, s_cents: int, f_cents: int
) -> tuple[TraderPart, ...]:
    sign = 1 if side is Side.BUY else -1
    n = largest_remainder(n_cents, shares, capped=False)
    k = largest_remainder(k_cents, shares, capped=False)
    f = largest_remainder(f_cents, shares, capped=False)
    c = {t: n[t] + sign * k[t] for t in shares}
    for t in sorted(shares):
        if n[t] <= 0 or c[t] <= 0:
            raise NoAmountError(f"no amount left for {t}: notional {n[t]}, net {c[t]} cents")
    s = largest_remainder(s_cents, c, capped=False)
    for t in sorted(shares):
        if s[t] <= 0:
            raise NoAmountError(f"no SEK amount left for {t}")
    with localcontext(Context(prec=28)):  # independent of the caller's context
        return tuple(
            TraderPart(
                t,
                side,
                Decimal(shares[t]),
                n[t] * _CENT,
                k[t] * _CENT,
                c[t] * _CENT,
                s[t] * _CENT,
                f[t] * _CENT if f[t] else None,
            )
            for t in sorted(shares)
        )


def split_market(
    side: Side,
    quantities: Mapping[str, Decimal],
    *,
    notional: Decimal,
    commission: Decimal,
    sek_equiv: Decimal,
    fx_fee_sek: Decimal,
    currency: str,
) -> tuple[TraderPart, ...]:
    """Split one market fill: N, K, F by market shares, sek_equiv by C_i."""
    shares = _weights(quantities)
    with localcontext(Context(prec=28)):
        n, k = to_cents("notional", notional), to_cents("commission", commission)
        s, f = to_cents("sek_equiv", sek_equiv), to_cents("fx_fee_sek", fx_fee_sek)
    if currency == "SEK" and (f or s != (n + k if side is Side.BUY else n - k)):
        raise ValueError("a SEK fill has no FX fee and sek_equiv equal to its net amount")
    return _parts(side, shares, n, k, s, f)


def split_internal(
    buyers: Mapping[str, Decimal],
    sellers: Mapping[str, Decimal],
    *,
    open_price: Decimal,
    fx_rate_sek: Decimal,
    currency: str,
) -> tuple[TraderPart, ...]:
    """Split an internal cross at the open on each side; buyers first, no costs."""
    b, s = _weights(buyers), _weights(sellers)
    if sum(b.values()) != sum(s.values()):
        raise ValueError("internal buys and sells differ")
    for name, v in (("open_price", open_price), ("fx_rate_sek", fx_rate_sek)):
        if not v.is_finite() or v <= 0:
            raise ValueError(f"{name} must be a finite Decimal > 0, got {v}")
    if currency == "SEK" and fx_rate_sek != 1:
        raise ValueError(f"fx rate for SEK must be 1, got {fx_rate_sek}")
    with localcontext(Context(prec=28)):
        nx = (sum(b.values()) * open_price).quantize(_CENT, ROUND_HALF_UP)
        sx = (nx * fx_rate_sek).quantize(_CENT, ROUND_HALF_UP)
        n_cents, s_cents = to_cents("notional", nx), to_cents("sek", sx)
    return _parts(Side.BUY, b, n_cents, 0, s_cents, 0) + _parts(
        Side.SELL, s, n_cents, 0, s_cents, 0
    )
