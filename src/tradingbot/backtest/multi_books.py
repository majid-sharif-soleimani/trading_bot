"""Per-trader books of the multi-trader engine, reconciled with SimBroker every session."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_FLOOR, Context, Decimal, localcontext
from fractions import Fraction
from math import floor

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
    """NAV and its running peak for the drawdown rules, flow-adjusted.

    Call `update` at every close with the NAV before that close's flows, then `rebase` with the
    NAV after them (optional without a flow). A flow takes effect lazily: the next `update` first
    scales the peak by NAV after / NAV before, so nothing changes between two closes.

    Until the first flow, `nav` and `peak` are the raw SEK values: not dividing keeps a drawdown at
    the limit exact. After it, `peak` is 1 and `nav` the exact ratio, rounded half up to 20
    decimals: a drawdown at a limit stays at it and `nav` never exceeds `peak`.
    """

    def __init__(self, start: Decimal) -> None:
        # without capital there is no NAV to fall: the index stays at 1 until it is funded
        self.nav = self.peak = self._raw = start or _ONE
        self._base = start  # NAV after the flows of the last close
        self._peak = Fraction(self.peak)
        self._chained = False

    def update(self, nav: Decimal) -> None:
        if not self._base:
            return  # no capital: frozen
        if self._base != self._raw:
            base = Fraction(self._base)
            self._peak = self._peak * base / Fraction(self._raw) if self._raw else base
            self._chained = True
        self._raw = self._base = nav
        self._peak = max(self._peak, Fraction(nav))
        if not self._chained:
            self.nav, self.peak = nav, max(self.peak, nav)
            return
        with localcontext(Context(prec=28)):
            units = floor(Fraction(nav) / self._peak * 10**20 + Fraction(1, 2))
            self.nav, self.peak = units * Decimal("1e-20"), _ONE

    def rebase(self, nav: Decimal) -> None:
        self._base = nav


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

    def transfer(self, tid: str, amount: Decimal) -> None:
        """Move SEK from `unallocated` to the trader (negative: back)."""
        self.by_trader[tid].credit(BASE_CURRENCY, amount)
        self.unallocated -= amount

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
