"""Deterministic day-by-day single-trader backtest engine.

A decision is taken after the close of session D (snapshot and FX limited to D);
its orders fill at the raw open of the next session through `fill_costs`, using the
FX fixing for the fill day. No database, clock or network. See docs/design/backtest.md.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Context, Decimal, localcontext
from enum import Enum, StrEnum
from itertools import pairwise
from types import MappingProxyType

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.costs import CostConfig, FillCosts
from tradingbot.backtest.fx import FxTable
from tradingbot.backtest.sim_broker import SimBroker
from tradingbot.domain.market import Bar, FxRate, Instrument
from tradingbot.domain.side import Side
from tradingbot.strategies.base import MarketSnapshot, PositionsView, Strategy, TargetPortfolio

log = logging.getLogger(__name__)
_CENT = Decimal("0.01")


class Schedule(Enum):
    ONCE = "once"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class CashEventKind(StrEnum):
    DIVIDEND = "dividend"
    SPLIT = "split"


class NoteReason(StrEnum):
    """Why an order was not filled as planned (quantity on the note is the requested one)."""

    DEFERRED_NO_BAR = "deferred_no_bar"
    CANCELLED_REPLACED = "cancelled_replaced"
    SKIPPED_NO_CASH = "skipped_no_cash"
    SKIPPED_NO_PROCEEDS = "skipped_no_proceeds"
    REDUCED_FOR_CASH = "reduced_for_cash"
    DROPPED_AFTER_SPLIT = "dropped_after_split"
    UNFILLED_AT_END = "unfilled_at_end"
    # Multi-trader engine only.
    HALT_CANCELLED = "halt_cancelled"
    REDUCED_COUNTERPARTY = "reduced_counterparty"  # a sell whose crossing buyer was cut
    NO_PROCEEDS_ALERT = "no_proceeds_alert"
    DROPPED_BY_RISK = "dropped_by_risk"
    BLOCKED_BY_RISK = "blocked_by_risk"


@dataclass(frozen=True)
class EquityPoint:
    session: date
    total_value_sek: Decimal
    cash: Mapping[str, Decimal]
    positions: Mapping[str, Decimal]


@dataclass(frozen=True)
class Fill:
    session: date
    symbol: str
    side: Side
    quantity: Decimal
    costs: FillCosts


@dataclass(frozen=True)
class CashEvent:
    """Dividend credit or split cash-out, in the instrument currency."""

    session: date
    symbol: str
    kind: CashEventKind
    currency: str
    amount: Decimal
    quantity_before: Decimal
    quantity_after: Decimal


@dataclass(frozen=True)
class OrderNote:
    """Order not filled as planned."""

    session: date
    symbol: str
    side: Side
    quantity: Decimal
    reason: NoteReason


@dataclass(frozen=True)
class Decision:
    as_of: date
    target: TargetPortfolio


@dataclass(frozen=True)
class BacktestResult:
    equity_curve: tuple[EquityPoint, ...]
    fills: tuple[Fill, ...]
    cash_events: tuple[CashEvent, ...]
    order_notes: tuple[OrderNote, ...]
    decisions: tuple[Decision, ...]
    data_snapshot: str


@dataclass(frozen=True)
class _Order:
    symbol: str
    side: Side
    quantity: Decimal
    noted: bool = False  # a deferral is noted once


@dataclass
class _OnceSlots:
    """The unbought slots of `once`; rules in docs/design/backtest.md.

    A symbol goes unasked -> open -> bought (or from unasked to never bought). Each weight is
    taken on the day the symbol is asked for, so weights are assumed not to depend on the date.
    `decisions` record the full target, but only the fresh symbols of that day are acted on.
    """

    unasked: set[str]  # no session with a bar yet, so the strategy's choice is open
    open: dict[str, Decimal] = field(default_factory=dict)  # wanted but not bought: the weight
    skipped: set[str] = field(default_factory=set)  # a skip for cash is noted once per slot

    def newly_tradable(self, day: date, bar_on: Mapping[str, Mapping[date, Bar]]) -> set[str]:
        return {s for s in self.unasked if day in bar_on[s]}

    def choose(self, symbols: set[str], target: TargetPortfolio) -> None:
        """Fix the weights of `symbols`; a symbol without one is never bought."""
        self.unasked -= symbols
        self.open |= {s: w for s in symbols if (w := target.weights.get(s, Decimal(0))) > 0}

    def after_fills(self, fills: Sequence[Fill], notes: Sequence[OrderNote]) -> list[OrderNote]:
        """Close the slots of any buy, also a reduced one; return the notes without repeats."""
        for f in fills:
            self.open.pop(f.symbol, None)
        skips = [n for n in notes if n.reason is NoteReason.SKIPPED_NO_CASH]
        repeats = [n for n in skips if n.symbol in self.skipped]
        self.skipped |= {n.symbol for n in skips}
        return [n for n in notes if n not in repeats]

    def to_order(self, pending: Sequence[_Order]) -> dict[str, Decimal]:
        waiting = {o.symbol for o in pending}
        return {s: w for s, w in self.open.items() if s not in waiting}


def decision_sessions(sessions: Sequence[date], schedule: Schedule) -> frozenset[date]:
    """Sessions after whose close a decision is taken (never the last session)."""
    if not sessions:
        return frozenset()
    days = {sessions[0]}
    if schedule is Schedule.DAILY:
        days.update(sessions)
    elif schedule is not Schedule.ONCE:
        for cur, nxt in pairwise(sessions):
            if schedule is Schedule.WEEKLY:
                changed = cur.isocalendar()[:2] != nxt.isocalendar()[:2]
            else:
                changed = (cur.year, cur.month) != (nxt.year, nxt.month)
            if changed:
                days.add(cur)
    days.discard(sessions[-1])
    return frozenset(days)


def equity_point(
    day: date, total: Decimal, cash: dict[str, Decimal], positions: dict[str, Decimal]
) -> EquityPoint:
    value = total.quantize(_CENT, ROUND_HALF_UP)
    return EquityPoint(day, value, MappingProxyType(cash), MappingProxyType(positions))


def check_inputs(
    instruments: Sequence[Instrument],
    bars: Mapping[str, Sequence[Bar]],
    sessions: Sequence[date],
    start: date,
    end: date,
) -> tuple[list[date], dict[str, Instrument]]:
    """The sessions of the window and the instruments by symbol."""
    if start > end:
        raise ValueError("start must not be after end")
    if list(sessions) != sorted(set(sessions)):
        raise ValueError("sessions must be ascending and unique")
    by_symbol = {i.symbol: i for i in instruments}
    if set(bars) != set(by_symbol):
        raise ValueError("bars must be given for exactly the instruments")
    return [d for d in sessions if start <= d <= end], by_symbol


def run_backtest(
    *,
    strategy: Strategy,
    instruments: Sequence[Instrument],
    bars: Mapping[str, Sequence[Bar]],
    fx_rates: Sequence[FxRate],
    sessions: Sequence[date],
    start: date,
    end: date,
    schedule: Schedule,
    initial_cash_sek: Decimal,
    cost_config: CostConfig,
    corporate_actions: Mapping[str, CorporateActions] | None = None,
    data_snapshot: str = "",
) -> BacktestResult:
    days, by_symbol = check_inputs(instruments, bars, sessions, start, end)
    bar_on = {s: {b.day: b for b in series} for s, series in bars.items()}
    fx = FxTable(fx_rates)
    broker = SimBroker(by_symbol, cost_config, initial_cash_sek)
    snapshot_bars = {s: tuple(series) for s, series in sorted(bars.items())}
    decide_on = decision_sessions(days, schedule)
    dividends, splits = index_actions(corporate_actions or {}, days)

    equity: list[EquityPoint] = []
    fills: list[Fill] = []
    events: list[CashEvent] = []
    notes: list[OrderNote] = []
    decisions: list[Decision] = []
    pending: list[_Order] = []
    last_close: dict[str, Decimal] = {}
    slots = _OnceSlots(set(by_symbol)) if schedule is Schedule.ONCE else None

    for day in days:
        # Before the open: dividends to holders of record at the previous close, then splits.
        for div in dividends.get(day, ()):
            qty = broker.quantity(div.symbol)
            credit = broker.apply_dividend(div.symbol, div.amount)
            if qty > 0:
                ccy = by_symbol[div.symbol].currency
                events.append(
                    CashEvent(day, div.symbol, CashEventKind.DIVIDEND, ccy, credit, qty, qty)
                )
        for spl in splits.get(day, ()):
            prev_close = last_close.get(spl.symbol)
            if prev_close is None:
                if broker.quantity(spl.symbol) > 0:
                    raise ValueError(f"split {spl.symbol} {day}: no previous close")
                continue
            res = broker.apply_split(spl.symbol, spl.ratio, prev_close)
            last_close[spl.symbol] = split_close(prev_close, spl.ratio)
            pending = _rescale_pending(day, pending, spl.symbol, spl.ratio, notes)
            if res.quantity_before > 0:
                ccy = by_symbol[spl.symbol].currency
                events.append(
                    CashEvent(
                        day,
                        spl.symbol,
                        CashEventKind.SPLIT,
                        ccy,
                        res.cash_credit,
                        res.quantity_before,
                        res.quantity_after,
                    )
                )

        # Open: fill pending orders, sells before buys, symbols sorted.
        n_fills, n_notes = len(fills), len(notes)
        pending = _fill_pending(
            day, pending, broker, bar_on, by_symbol, fx, fills, notes, last=day == days[-1]
        )

        if slots is not None:
            notes[n_notes:] = slots.after_fills(fills[n_fills:], notes[n_notes:])

        # Close: value with carried-forward raw closes.
        for sym in by_symbol:
            bar = bar_on[sym].get(day)
            if bar is not None:
                last_close[sym] = bar.close
        total = broker.market_value(last_close, rate_fn(fx, day))
        equity.append(equity_point(day, total, broker.cash, broker.positions))

        fresh: set[str] = set()
        if slots is not None and day != days[-1]:
            fresh = slots.newly_tradable(day, bar_on)
        if day in decide_on or fresh:
            for o in pending if slots is None else ():
                notes.append(
                    OrderNote(day, o.symbol, o.side, o.quantity, NoteReason.CANCELLED_REPLACED)
                )
            snapshot = MarketSnapshot(day, snapshot_bars)
            target = strategy.target_weights(day, snapshot, PositionsView(broker.positions))
            target.validate_against(snapshot)
            decisions.append(Decision(day, target))
            if slots is None:
                view = fx.view(day)
                value = broker.market_value(last_close, rate_fn(view, day))
                pending = _size_orders(day, target.weights, value, broker, bar_on, by_symbol, view)
            else:
                slots.choose(fresh, target)
        if slots is not None and day != days[-1] and (buys := slots.to_order(pending)):
            # Only unbought symbols without a pending order are sized, each from its weight of
            # the initial cash; nothing bought is traded again. Costs and price moves up to the
            # fill can still take a slot past its share, at the expense of later fills.
            new = _size_orders(
                day,
                buys,
                initial_cash_sek,
                broker,
                bar_on,
                {s: by_symbol[s] for s in buys},
                fx.view(day),
            )
            pending = sorted([*pending, *new], key=lambda o: o.symbol)

    for o in pending:
        notes.append(OrderNote(days[-1], o.symbol, o.side, o.quantity, NoteReason.UNFILLED_AT_END))
    return BacktestResult(
        tuple(equity), tuple(fills), tuple(events), tuple(notes), tuple(decisions), data_snapshot
    )


def index_actions(
    actions: Mapping[str, CorporateActions], days: Sequence[date]
) -> tuple[dict[date, list[Dividend]], dict[date, list[Split]]]:
    valid = set(days)
    dividends: dict[date, list[Dividend]] = {}
    splits: dict[date, list[Split]] = {}
    for symbol in sorted(actions):
        for d in actions[symbol].dividends:
            if d.ex_date in valid:
                dividends.setdefault(d.ex_date, []).append(d)
            elif days and days[0] <= d.ex_date <= days[-1]:
                raise ValueError(f"dividend {symbol} {d.ex_date} is not a session")
        for s in actions[symbol].splits:
            if s.day in valid:
                splits.setdefault(s.day, []).append(s)
            elif days and days[0] <= s.day <= days[-1]:
                raise ValueError(f"split {symbol} {s.day} is not a session")
    return dividends, splits


def fill_rate(fx: FxTable, currency: str, day: date) -> Decimal:
    """The fixing of the fill day, else the latest earlier one (logged)."""
    quote = fx.rate_on(currency, day)
    if quote.fixing_day != day:
        log.info("FX %s for %s: using fixing of %s", currency, day, quote.fixing_day)
    return quote.rate


def _fill_pending(
    day: date,
    pending: Sequence[_Order],
    broker: SimBroker,
    bar_on: Mapping[str, Mapping[date, Bar]],
    by_symbol: Mapping[str, Instrument],
    fx: FxTable,
    fills: list[Fill],
    notes: list[OrderNote],
    *,
    last: bool,
) -> list[_Order]:
    deferred: list[_Order] = []
    for order in pending:  # already ordered sells first, then buys, by symbol
        bar = bar_on[order.symbol].get(day)
        if bar is None:
            if order.noted or last:
                deferred.append(order)
            else:
                notes.append(
                    OrderNote(
                        day, order.symbol, order.side, order.quantity, NoteReason.DEFERRED_NO_BAR
                    )
                )
                deferred.append(replace(order, noted=True))
            continue
        ccy = by_symbol[order.symbol].currency
        rate = fill_rate(fx, ccy, day)
        out = broker.execute_order(
            order.symbol, order.side, order.quantity, open_price=bar.open, fx_rate=rate
        )
        if out.costs is None:
            reason = (
                NoteReason.SKIPPED_NO_PROCEEDS
                if out.skip == "no_proceeds"
                else NoteReason.SKIPPED_NO_CASH
            )
            notes.append(OrderNote(day, order.symbol, order.side, order.quantity, reason))
            continue
        if out.reduced:
            notes.append(
                OrderNote(
                    day, order.symbol, order.side, order.quantity, NoteReason.REDUCED_FOR_CASH
                )
            )
        fills.append(Fill(day, order.symbol, order.side, out.costs.quantity, out.costs))
    return deferred


def scale_shares(quantity: Decimal, ratio: Decimal) -> Decimal:
    """Pre-split shares in post-split shares, rounded down."""
    with localcontext(Context(prec=28)):
        return (quantity * ratio).to_integral_value(ROUND_FLOOR)


def split_close(close: Decimal, ratio: Decimal) -> Decimal:
    """A carried close in post-split shares, which keeps the valuation split-adjusted."""
    with localcontext(Context(prec=28)):
        return close / ratio


def _rescale_pending(
    day: date,
    pending: Sequence[_Order],
    symbol: str,
    ratio: Decimal,
    notes: list[OrderNote],
) -> list[_Order]:
    """Orders were sized in pre-split shares; scale them to post-split shares (floor)."""
    out: list[_Order] = []
    for o in pending:
        if o.symbol != symbol:
            out.append(o)
            continue
        qty = scale_shares(o.quantity, ratio)
        if qty > 0:
            out.append(replace(o, quantity=qty))
        else:
            notes.append(
                OrderNote(day, o.symbol, o.side, o.quantity, NoteReason.DROPPED_AFTER_SPLIT)
            )
    return out


def _size_orders(
    day: date,
    weights: Mapping[str, Decimal],
    value: Decimal,
    broker: SimBroker,
    bar_on: Mapping[str, Mapping[date, Bar]],
    by_symbol: Mapping[str, Instrument],
    fx_view: FxTable,
) -> list[_Order]:
    """Target quantities of `value` SEK from raw closes and FX known at `day` only."""
    sells: list[_Order] = []
    buys: list[_Order] = []
    for symbol in sorted(by_symbol):
        bar = bar_on[symbol].get(day)
        if bar is None:  # stale on the decision day: keep the current quantity
            continue
        rate = fx_view.rate_on(by_symbol[symbol].currency, day).rate
        weight = weights.get(symbol, Decimal(0))
        with localcontext(Context(prec=28)):
            want = (weight * value / (bar.close * rate)).to_integral_value(ROUND_FLOOR)
        diff = want - broker.quantity(symbol)
        if diff > 0:
            buys.append(_Order(symbol, Side.BUY, diff))
        elif diff < 0:
            sells.append(_Order(symbol, Side.SELL, -diff))
    return sells + buys


def rate_fn(fx: FxTable, day: date) -> Callable[[str], Decimal]:
    def rate(currency: str) -> Decimal:
        return fx.rate_on(currency, day).rate

    return rate
