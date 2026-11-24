"""SimBroker: positions and cash per currency for the backtest.

Fills go through `fill_costs`; cash never goes negative in any currency. Whole shares
only. No database, clock or network.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Context, Decimal, localcontext
from typing import Literal

from tradingbot.backtest.costs import CostConfig, FillCosts, NoProceedsError, fill_costs
from tradingbot.backtest.fx import BASE_CURRENCY
from tradingbot.domain.market import Instrument
from tradingbot.domain.side import Side

_CENT = Decimal("0.01")
_ZERO = Decimal(0)


@dataclass(frozen=True)
class FillOutcome:
    """`costs` is None when nothing was filled; `skip` then says why."""

    requested: Decimal
    costs: FillCosts | None
    skip: Literal["no_cash", "no_proceeds"] | None = None

    @property
    def reduced(self) -> bool:
        return self.costs is not None and self.costs.quantity < self.requested


@dataclass(frozen=True)
class SplitResult:
    quantity_before: Decimal
    quantity_after: Decimal
    cash_credit: Decimal


def market_value(
    positions: Mapping[str, Decimal],
    cash: Mapping[str, Decimal],
    instruments: Mapping[str, Instrument],
    closes: Mapping[str, Decimal],
    fx_rate: Callable[[str], Decimal],
) -> Decimal:
    """Total in SEK, unrounded: positions at `closes` plus cash, at `fx_rate(ccy)`."""
    with localcontext(Context(prec=28)):
        total = _ZERO
        for symbol, qty in positions.items():
            total += qty * closes[symbol] * fx_rate(instruments[symbol].currency)
        for ccy, amount in cash.items():
            if amount:
                total += amount * fx_rate(ccy)
        return total


class SimBroker:
    def __init__(
        self,
        instruments: Mapping[str, Instrument],
        cost_config: CostConfig,
        initial_cash_sek: Decimal,
    ) -> None:
        if not initial_cash_sek.is_finite() or initial_cash_sek <= 0:
            raise ValueError("initial cash must be a finite Decimal > 0")
        self._instruments = dict(instruments)
        self._cfg = cost_config
        self._positions: dict[str, Decimal] = {}
        self._cash: dict[str, Decimal] = {BASE_CURRENCY: initial_cash_sek}

    @property
    def positions(self) -> dict[str, Decimal]:
        return dict(sorted(self._positions.items()))

    @property
    def cash(self) -> dict[str, Decimal]:
        return dict(sorted(self._cash.items()))

    def quantity(self, symbol: str) -> Decimal:
        return self._positions.get(symbol, _ZERO)

    def execute_order(
        self, symbol: str, side: Side, quantity: Decimal, *, open_price: Decimal, fx_rate: Decimal
    ) -> FillOutcome:
        """Fill at `open_price`; a buy is reduced to what cash allows; overselling raises."""
        inst = self._instruments[symbol]

        def price(q: Decimal) -> FillCosts:
            return fill_costs(
                side,
                quantity=q,
                ref_price=open_price,
                mic=inst.exchange,
                currency=inst.currency,
                fx_rate_sek=fx_rate,
                cfg=self._cfg,
            )

        qty = quantity
        if side is Side.SELL:
            if qty > self.quantity(symbol):
                raise ValueError(f"oversell {symbol}: {qty} > {self.quantity(symbol)}")
            try:
                costs = price(qty)
            except NoProceedsError:  # costs reach the notional
                return FillOutcome(quantity, None, "no_proceeds")
        elif qty > 0 and not self._fits(price(qty)):
            lo, hi = 0, int(qty)  # cost is non-decreasing in quantity: binary search
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self._fits(price(Decimal(mid))):
                    lo = mid
                else:
                    hi = mid - 1
            qty = Decimal(lo)
        if qty <= 0:
            return FillOutcome(quantity, None, "no_cash")
        if side is Side.BUY:
            costs = price(qty)
        for ccy, amount in costs.net_cash.items():
            self._cash[ccy] = self._cash.get(ccy, _ZERO) + amount
        sign = 1 if side is Side.BUY else -1
        new_qty = self.quantity(symbol) + sign * qty
        if new_qty:
            self._positions[symbol] = new_qty
        else:
            self._positions.pop(symbol, None)
        return FillOutcome(quantity, costs)

    def _fits(self, costs: FillCosts) -> bool:
        return all(self._cash.get(c, _ZERO) + a >= 0 for c, a in costs.net_cash.items())

    def apply_dividend(self, symbol: str, amount_per_share: Decimal) -> Decimal:
        """Credit holders (current quantity = previous close) in the instrument currency."""
        qty = self.quantity(symbol)
        if qty <= 0:
            return _ZERO
        with localcontext(Context(prec=28)):
            credit = (qty * amount_per_share).quantize(_CENT, ROUND_HALF_UP)
        self._credit(self._instruments[symbol].currency, credit)
        return credit

    def apply_split(self, symbol: str, ratio: Decimal, previous_close: Decimal) -> SplitResult:
        """Scale the quantity; a fractional remainder is cashed out at previous_close/ratio."""
        lot = {"": self.quantity(symbol)}
        return self.apply_split_lots(symbol, ratio, previous_close, lot)[""]

    def apply_split_lots(
        self, symbol: str, ratio: Decimal, previous_close: Decimal, lots: Mapping[str, Decimal]
    ) -> dict[str, SplitResult]:
        """Split each trader's lot on its own: floor and cash-in-lieu per lot."""
        if sum(lots.values(), _ZERO) != self.quantity(symbol):
            raise ValueError(f"split {symbol}: lots do not sum to the position")
        out: dict[str, SplitResult] = {}
        with localcontext(Context(prec=28)):
            for owner, before in lots.items():
                scaled = before * ratio
                after = scaled.to_integral_value(ROUND_FLOOR)
                credit = ((scaled - after) * previous_close / ratio).quantize(_CENT, ROUND_HALF_UP)
                out[owner] = SplitResult(before, after, credit)
            after_total = sum((r.quantity_after for r in out.values()), _ZERO)
            credit_total = sum((r.cash_credit for r in out.values()), _ZERO)
        if after_total:
            self._positions[symbol] = after_total
        else:
            self._positions.pop(symbol, None)
        if credit_total:
            self._credit(self._instruments[symbol].currency, credit_total)
        return out

    def _credit(self, currency: str, amount: Decimal) -> None:
        self._cash[currency] = self._cash.get(currency, _ZERO) + amount

    def market_value(
        self, closes: Mapping[str, Decimal], fx_rate: Callable[[str], Decimal]
    ) -> Decimal:
        return market_value(self._positions, self._cash, self._instruments, closes, fx_rate)
