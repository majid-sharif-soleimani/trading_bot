"""Per-trader books of the multi-trader engine, reconciled with SimBroker every session."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_FLOOR, Context, Decimal, localcontext

from tradingbot.backtest.engine import EquityPoint, equity_point
from tradingbot.backtest.fx import BASE_CURRENCY
from tradingbot.backtest.multi_types import EngineTrader
from tradingbot.backtest.sim_broker import SimBroker, market_value
from tradingbot.coordinator import TraderPart
from tradingbot.domain.market import Instrument
from tradingbot.domain.side import Side

_CENT = Decimal("0.01")
_ZERO = Decimal(0)
_ONE = Decimal(1)


def _add(table: dict[str, Decimal], key: str, amount: Decimal) -> None:
    table[key] = table.get(key, _ZERO) + amount


@dataclass
class Book:
    """One trader's sub-account: cash per currency and whole shares per symbol."""

    cash: dict[str, Decimal]
    positions: dict[str, Decimal] = field(default_factory=dict)

    def set_position(self, symbol: str, quantity: Decimal) -> None:
        if quantity:
            self.positions[symbol] = quantity
        else:
            self.positions.pop(symbol, None)

    def credit(self, currency: str, amount: Decimal) -> None:
        _add(self.cash, currency, amount)

    def trade(self, symbol: str, part: TraderPart) -> None:
        """The foreign leg is converted in full, so only SEK cash moves."""
        sign = 1 if part.side is Side.BUY else -1
        self.credit(BASE_CURRENCY, -sign * part.sek - (part.fx_fee_sek or _ZERO))
        self.set_position(symbol, self.positions.get(symbol, _ZERO) + sign * part.quantity)

    def point(self, day: date, value: Decimal) -> EquityPoint:
        cash, positions = sorted(self.cash.items()), sorted(self.positions.items())
        return equity_point(day, value, dict(cash), dict(positions))


class Index:
    """NAV and its running peak for the drawdown rules.

    With constant shares there are no flows, so the raw NAV is the performance index up to a
    constant factor; not dividing by the start keeps a drawdown at the limit exact.
    """

    def __init__(self, start: Decimal) -> None:
        # a trader with a zero share has no NAV to fall: its index stays at 1
        self._has_capital = bool(start)
        self.nav = self.peak = start or _ONE

    def update(self, nav: Decimal) -> None:
        if self._has_capital:
            self.nav, self.peak = nav, max(self.peak, nav)


class Books:
    def __init__(
        self,
        traders: Sequence[EngineTrader],
        capital: Decimal,
        instruments: Mapping[str, Instrument],
    ) -> None:
        self._instruments = instruments
        self.by_trader: dict[str, Book] = {}
        with localcontext(Context(prec=28)):
            for t in sorted(traders, key=lambda t: t.trader_id):
                sek = (t.share * capital).quantize(_CENT, ROUND_FLOOR)
                self.by_trader[t.trader_id] = Book({BASE_CURRENCY: sek})
            owned = sum((b.cash[BASE_CURRENCY] for b in self.by_trader.values()), _ZERO)
            self.unallocated = capital - owned
        if self.unallocated < 0:
            raise ValueError("shares sum to more than 1")

    def lots(self, symbol: str) -> dict[str, Decimal]:
        return {t: b.positions[symbol] for t, b in self.by_trader.items() if symbol in b.positions}

    def navs(
        self, closes: Mapping[str, Decimal], fx_rate: Callable[[str], Decimal]
    ) -> dict[str, Decimal]:
        """Unrounded SEK value per trader."""
        return {
            t: market_value(b.positions, b.cash, self._instruments, closes, fx_rate)
            for t, b in self.by_trader.items()
        }

    def capital(self, navs: Mapping[str, Decimal]) -> Decimal:
        with localcontext(Context(prec=28)):
            return sum(navs.values(), _ZERO) + self.unallocated

    def reconcile(self, where: str, broker: SimBroker) -> None:
        """Raise unless no cash is negative and the books sum exactly to the broker's state."""
        cash: dict[str, Decimal] = {BASE_CURRENCY: self.unallocated}
        positions: dict[str, Decimal] = {}
        for tid, book in self.by_trader.items():
            for ccy, amount in book.cash.items():
                if amount < 0:
                    raise RuntimeError(f"{where}: negative {ccy} cash of {tid}: {amount}")
                _add(cash, ccy, amount)
            for symbol, qty in book.positions.items():
                if qty < 0:
                    raise RuntimeError(f"{where}: negative {symbol} position of {tid}: {qty}")
                _add(positions, symbol, qty)
        for what, ours, theirs in (
            ("cash", cash, broker.cash),
            ("positions", positions, broker.positions),
        ):
            for key in sorted(set(ours) | set(theirs)):
                a, b = ours.get(key, _ZERO), theirs.get(key, _ZERO)
                if a != b:
                    raise RuntimeError(f"{where}: {what} of {key}: books {a}, broker {b}")
