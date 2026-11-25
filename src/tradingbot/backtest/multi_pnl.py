"""Value and explain a multi-trader run from its posted lines and market data (pure; no DB).

Per trader and session (docs/design/multi-trader.md, Q8):
NAV - net capital = booked P&L + FX revaluation + unrealised price gain, where booked P&L is
minus the `amount_sek` of every account except cash, position and allocated_capital.
NAV comes from the folded quantities, never from the engine; the engine's NAV is only compared.
Net capital and dividends are compared with the engine's start cash, transfers and events, since a
balanced booking on a wrong account would keep the identity.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import TypedDict

from tradingbot.backtest.corporate_actions import CorporateActions
from tradingbot.backtest.engine import CashEventKind, EquityPoint, index_actions, split_close
from tradingbot.backtest.fx import BASE_CURRENCY, FxTable
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.domain.market import Bar, FxRate
from tradingbot.ledger.posting import CENT, HALF_CENT, AccountKey, EntryDraft, LineDraft, round2
from tradingbot.traders.config import UNALLOCATED

_ZERO = Decimal(0)
# Every sum and product of the decomposition is exact; rounding one would raise `Inexact`.
_EXACT = Context(prec=100, traps=[Inexact, InvalidOperation, DivisionByZero, Overflow])
_ROUNDING = Context(prec=100)  # for the few values that are rounded to cents
_NAV_TOLERANCE = HALF_CENT + Decimal("1e-9")  # equity points are rounded to 0.01


class PnlError(RuntimeError):
    """The posted lines, the market data and the engine's NAV do not agree."""


@dataclass(frozen=True)
class MarketData:
    """The engine's market inputs, as given to `run_multi_backtest`."""

    bars: Mapping[str, Sequence[Bar]]
    fx_rates: Sequence[FxRate]
    corporate_actions: Mapping[str, CorporateActions] = field(default_factory=dict)


class SnapshotValues(TypedDict):
    """Columns of a `snapshots` row, without the scenario."""

    snapshot_date: date
    trader_id: str | None
    nav_sek: Decimal
    cash_sek: Decimal
    positions_sek: Decimal
    net_capital_sek: Decimal


@dataclass(frozen=True)
class DayPnl:
    """One trader (or `unallocated`; None = the system) at one close: unrounded SEK, gain > 0."""

    trader_id: str | None
    session: date
    nav: Decimal
    cash: Decimal
    positions: Decimal
    net_capital: Decimal
    booked: Mapping[str, Decimal]  # per account kind; a cost is negative
    fx_revaluation: Decimal
    unrealised: Decimal

    def snapshot(self) -> SnapshotValues:
        with localcontext(_ROUNDING):
            nav, cash, positions, capital = (
                x.quantize(CENT, ROUND_HALF_UP)
                for x in (self.nav, self.cash, self.positions, self.net_capital)
            )
        return SnapshotValues(
            snapshot_date=self.session,
            trader_id=self.trader_id,
            nav_sek=nav,
            cash_sek=cash,
            positions_sek=positions,
            net_capital_sek=capital,
        )


@dataclass
class _Balance:
    amount: Decimal = _ZERO
    sek: Decimal = _ZERO
    quantity: Decimal = _ZERO


_Accounts = dict[AccountKey, _Balance]


def decompose_run(
    result: MultiResult,
    entries: Iterable[EntryDraft],
    instrument_ids: Mapping[str, int],
    market: MarketData,
) -> tuple[DayPnl, ...]:
    """Every session's rows: traders by id, `unallocated`, the system.

    Raises `PnlError` with run, day and trader if a foreign line is not at the day's fixing, a
    sale does not remove average cost, a held position has no close, the identity fails, or the
    net capital, the dividends or the NAV are not the engine's.
    """
    days = [p.session for p in result.equity_curve]
    _, splits = index_actions(market.corporate_actions, days)
    bar_on = {s: {b.day: b.close for b in series} for s, series in market.bars.items()}
    fx = FxTable(market.fx_rates)
    closes: dict[str, Decimal] = {}
    by_day: dict[date, list[LineDraft]] = defaultdict(list)
    for entry in entries:
        by_day[entry.entry_date] += entry.lines
    books: dict[str, _Accounts] = {t: {} for t in (*sorted(result.trader_equity), UNALLOCATED)}
    capital = {t: ps[0].cash[BASE_CURRENCY] for t, ps in result.trader_equity.items()}
    capital[UNALLOCATED] = result.start_unallocated_sek
    flows = {t: result.flows(t) for t in books}
    paid = _dividends(result, fx)
    dividends = dict.fromkeys(books, _ZERO)  # running totals
    out: list[DayPnl] = []
    with localcontext(_EXACT):
        for i, point in enumerate(result.equity_curve):
            day = point.session
            for split in splits.get(day, ()):
                if split.symbol in closes:
                    closes[split.symbol] = split_close(closes[split.symbol], split.ratio)
            closes |= {s: c[day] for s, c in bar_on.items() if day in c}
            for line in by_day.pop(day, ()):
                where = f"{result.run_id} {day} {line.account.trader_id}"
                if line.account.trader_id not in books:
                    raise PnlError(f"{where}: the trader has no book")
                if line.fx_rate_sek != (rate := fx.rate_on(line.currency, day).rate):
                    raise PnlError(
                        f"{where} {line.account.kind} {line.currency}: "
                        f"rate {line.fx_rate_sek}, fixing {rate}"
                    )
                _book(books[line.account.trader_id], line, where)
            prices = {instrument_ids[s]: c for s, c in closes.items() if s in instrument_ids}
            rows = [
                _value(t, day, accounts, prices, fx, f"{result.run_id} {day} {t}")
                for t, accounts in books.items()
            ]
            for t, row in zip(books, rows, strict=True):
                capital[t] += flows[t].get(day, _ZERO)
                dividends[t] += paid.get((day, t), _ZERO)
                booked = row.booked.get("dividends", _ZERO)
                for what, ours, engine in (
                    ("net capital", row.net_capital, capital[t]),
                    ("dividends", booked, dividends[t]),
                ):
                    if ours != engine:
                        raise PnlError(f"{result.run_id} {day} {t}: {what} {ours}, engine {engine}")
            rows.append(_system(day, rows))
            for row in rows:
                if row.trader_id is None:
                    _check_nav(result.run_id, row, point)
                elif row.trader_id != UNALLOCATED:
                    _check_nav(result.run_id, row, result.trader_equity[row.trader_id][i])
            out += rows
    if by_day:
        raise PnlError(f"{result.run_id} {min(by_day)}: entries outside the sessions of the run")
    return tuple(out)


def _dividends(result: MultiResult, fx: FxTable) -> dict[tuple[date, str], Decimal]:
    """SEK value of the engine's dividends per session and trader, each rounded like its line."""
    out: dict[tuple[date, str], Decimal] = defaultdict(Decimal)
    with localcontext(_ROUNDING):
        for e in result.cash_events:
            c = e.event
            if c.kind is CashEventKind.DIVIDEND:
                rate = fx.rate_on(c.currency, c.session).rate
                out[c.session, e.trader_id] += round2(c.amount * rate)
    return out


def _book(accounts: _Accounts, line: LineDraft, where: str) -> None:
    b = accounts.setdefault(line.account, _Balance())
    q = line.quantity or _ZERO
    if q < 0:
        # cost removed / basis = shares removed / shares; a closed position has no cost left
        error = abs(line.amount * b.quantity - b.amount * q)
        if -q > b.quantity or error > HALF_CENT * b.quantity:
            raise PnlError(
                f"{where} instrument {line.account.instrument_id}: {line.amount} for {q} shares "
                f"is not the average cost of {b.amount} for {b.quantity}"
            )
    b.amount += line.amount
    b.sek += line.amount_sek
    b.quantity += q


def _value(
    trader: str,
    day: date,
    accounts: _Accounts,
    prices: Mapping[int, Decimal],
    fx: FxTable,
    where: str,
) -> DayPnl:
    cash = positions = capital = revaluation = unrealised = _ZERO
    booked: dict[str, Decimal] = defaultdict(Decimal)
    for key, b in accounts.items():
        if key.kind == "allocated_capital":
            capital -= b.sek
            continue
        if key.kind not in ("cash", "position"):
            booked[key.kind] -= b.sek
            continue
        rate = fx.rate_on(key.currency, day).rate
        if key.instrument_id is None:
            cash += b.amount * rate
        elif b.quantity:
            if key.instrument_id not in prices:
                raise PnlError(f"{where}: no symbol or close for instrument {key.instrument_id}")
            value = b.quantity * prices[key.instrument_id]
            positions += value * rate
            unrealised += (value - b.amount) * rate
        # A closed foreign position keeps its SEK residual here.
        if key.currency != BASE_CURRENCY:
            revaluation += b.amount * rate - b.sek
    nav = cash + positions
    explained = sum(booked.values(), _ZERO) + revaluation + unrealised
    if nav - capital != explained:  # balanced entries give 0, not just 0.01 per foreign account
        raise PnlError(f"{where}: NAV - net capital {nav - capital}, explained P&L {explained}")
    return DayPnl(trader, day, nav, cash, positions, capital, dict(booked), revaluation, unrealised)


def _system(day: date, rows: Sequence[DayPnl]) -> DayPnl:
    booked: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        for kind, x in r.booked.items():
            booked[kind] += x
    return DayPnl(
        None,
        day,
        sum((r.nav for r in rows), _ZERO),
        sum((r.cash for r in rows), _ZERO),
        sum((r.positions for r in rows), _ZERO),
        sum((r.net_capital for r in rows), _ZERO),
        dict(booked),
        sum((r.fx_revaluation for r in rows), _ZERO),
        sum((r.unrealised for r in rows), _ZERO),
    )


def _check_nav(run_id: str, row: DayPnl, point: EquityPoint) -> None:
    if abs(row.nav - point.total_value_sek) > _NAV_TOLERANCE:
        who = row.trader_id or "system"
        raise PnlError(
            f"{run_id} {row.session} {who}: NAV {row.nav}, engine {point.total_value_sek}"
        )
