"""Post a multi-trader result to the ledger and reconcile the posted lines (pure; no DB).

`record_run` turns the result into ordered postings; `reconcile_run` folds balances from posted
lines only and compares them with the simulator state and every trader's book, every session.
The engine does not import the ledger. See docs/design/ledger.md.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from datetime import date
from decimal import Context, Decimal, localcontext

from tradingbot.backtest.engine import CashEventKind, EquityPoint, Fill
from tradingbot.backtest.fx import BASE_CURRENCY
from tradingbot.backtest.multi_types import (
    MultiResult,
    TraderCashEvent,
    TraderFillPart,
    Transfer,
)
from tradingbot.domain.side import Side
from tradingbot.ledger.posting import EntryDraft, LineDraft, Posting, post_deposit, post_withdrawal
from tradingbot.ledger.posting_cash import post_dividend
from tradingbot.ledger.posting_trade import (
    Applied,
    Conversion,
    PositionState,
    post_fill,
    post_split,
)
from tradingbot.traders.config import UNALLOCATED

SOURCE = "backtest"
_ID_LENGTH = 64  # events.broker_id
_ZERO = Decimal(0)
_FLAT = PositionState()
_Event = TraderCashEvent | TraderFillPart | Transfer


class ReconciliationError(RuntimeError):
    """The posted lines differ from the backtest result."""


def _pinned() -> AbstractContextManager[Context]:
    """Engine precision, so the result never depends on the caller's decimal context."""
    return localcontext(Context(prec=28))


def check_broker_id_length(run_id: str, traders: Iterable[str], symbols: Iterable[str]) -> None:
    """Raise if the longest broker id of such a run cannot be stored (callable before a run).

    A run id that fits here also fits `backtest:<run>` in the scenario column.
    """
    owners = sorted(traders)
    worst = [f"{run_id}:{date.min}:{BASE_CURRENCY}:{t}:deposit" for t in (*owners, UNALLOCATED)]
    worst += [f"{run_id}:{date.min}:{s}:{t}:dividend:2" for t in owners for s in symbols]
    worst += [f"{run_id}:{date.min}:{BASE_CURRENCY}:{t}:withdrawal" for t in owners]
    if len(longest := max(worst, key=len)) > _ID_LENGTH:
        raise ValueError(
            f"run id {run_id!r} needs broker ids of {len(longest)} characters, "
            f"at most {_ID_LENGTH} fit (e.g. {longest!r})"
        )


def record_run(result: MultiResult, instrument_ids: Mapping[str, int]) -> tuple[Posting, ...]:
    """Postings in booking order: deposits, then corporate actions, fills, transfers per session."""
    events: list[_Event] = [*result.cash_events, *result.trader_fills, *result.transfers]
    events.sort(key=_session)  # stable
    positions: dict[tuple[str, str], PositionState] = {}
    seen: dict[str, int] = defaultdict(int)
    with _pinned():
        out = _deposits(result)
        if events and _session(events[0]) <= out[0].event.event_date:
            raise ValueError(f"{result.run_id}: the first session already has events")
        for e in events:
            if isinstance(e, Transfer):
                out += _transfer(e, result.run_id)
                continue
            if isinstance(e, TraderFillPart):
                symbol, key = e.symbol, (e.part.trader_id, e.symbol)
                broker_id = e.broker_id(result.run_id)
            else:
                c = e.event
                symbol, key = c.symbol, (e.trader_id, c.symbol)
                broker_id = f"{result.run_id}:{c.session}:{symbol}:{e.trader_id}:{c.kind.value}"
                seen[broker_id] += 1
                if (n := seen[broker_id]) > 1:  # e.g. an ordinary and an extra dividend
                    broker_id += f":{n}"
            instrument, position = instrument_ids[symbol], positions.get(key, _FLAT)
            if isinstance(e, TraderFillPart):
                posting, positions[key] = _fill(e, instrument, position, broker_id)
            elif e.event.kind is CashEventKind.SPLIT:
                posting, positions[key] = _split(e, instrument, position, broker_id)
            else:
                posting = _dividend(e, instrument, broker_id)
            out.append(posting)
    ids = [p.event.broker_id or "" for p in out]
    if too_long := [i for i in ids if len(i) > _ID_LENGTH]:
        raise ValueError(f"broker id longer than {_ID_LENGTH} characters: {too_long[0]!r}")
    if len(set(ids)) != len(ids):
        raise ValueError(f"{result.run_id}: broker ids are not unique")
    return tuple(out)


def _session(e: _Event) -> date:
    return e.event.session if isinstance(e, TraderCashEvent) else e.session


def _transfer(e: Transfer, run_id: str) -> tuple[Posting, Posting]:
    """Withdrawal, then deposit; the entry of `unallocated` is named after the trader."""
    day, trader, amount = e.session, e.trader_id, abs(e.amount)
    base = f"{run_id}:{day}:{BASE_CURRENCY}:{trader}"
    if e.amount > 0:
        return (
            post_withdrawal(UNALLOCATED, amount, day, SOURCE, f"{base}:contra"),
            post_deposit(trader, amount, day, SOURCE, f"{base}:deposit"),
        )
    return (
        post_withdrawal(trader, amount, day, SOURCE, f"{base}:withdrawal"),
        post_deposit(UNALLOCATED, amount, day, SOURCE, f"{base}:contra"),
    )


def _deposits(result: MultiResult) -> list[Posting]:
    """The first point holds the start cash: nothing trades before its close (checked)."""
    first = result.equity_curve[0]
    day = first.session
    if first.positions or set(first.cash) != {BASE_CURRENCY}:
        raise ValueError(f"{result.run_id}: the first equity point is not pre-trade")
    start = {t: points[0].cash[BASE_CURRENCY] for t, points in result.trader_equity.items()}
    start[UNALLOCATED] = result.start_unallocated_sek
    if not any(start.values()):
        raise ValueError(f"{result.run_id}: no starting capital to deposit")
    return [
        post_deposit(t, sek, day, SOURCE, f"{result.run_id}:{day}:{BASE_CURRENCY}:{t}:deposit")
        for t, sek in start.items()
        if sek
    ]


def _fill(f: TraderFillPart, instrument: int, position: PositionState, broker_id: str) -> Applied:
    p = f.part
    foreign = f.currency != BASE_CURRENCY
    return post_fill(
        trader_id=p.trader_id,
        instrument_id=instrument,
        side="buy" if p.side is Side.BUY else "sell",
        quantity=p.quantity,
        price=f.price,
        notional=p.notional,
        commission=p.commission,
        currency=f.currency,
        fx_rate_sek=f.fx_rate_sek,
        position=position,
        day=f.session,
        source=SOURCE,
        broker_id=broker_id,
        conversion=Conversion(p.sek, p.foreign, p.fx_fee_sek) if foreign else None,
    )


def _split(e: TraderCashEvent, instrument: int, position: PositionState, broker_id: str) -> Applied:
    if e.ratio is None:
        raise ValueError(f"{broker_id}: split without a ratio")
    return post_split(
        trader_id=e.trader_id,
        instrument_id=instrument,
        numerator=e.ratio[0],
        denominator=e.ratio[1],
        currency=e.event.currency,
        fx_rate_sek=e.fx_rate_sek,
        position=position,
        day=e.event.session,
        source=SOURCE,
        broker_id=broker_id,
        cash_in_lieu=e.event.amount or None,
    )


def _dividend(e: TraderCashEvent, instrument: int, broker_id: str) -> Posting:
    return post_dividend(
        e.trader_id,
        instrument,
        e.event.amount,
        _ZERO,  # withholding: the simulator credits the dividend in full
        e.event.currency,
        e.fx_rate_sek,
        e.event.session,
        SOURCE,
        broker_id,
    )


def reconcile_run(
    result: MultiResult, entries: Iterable[EntryDraft], instrument_ids: Mapping[str, int]
) -> None:
    """Raise `ReconciliationError` at the first session whose folded balances differ.

    Compares cash per currency and shares per symbol: each trader and `unallocated` with their
    books, then their sum with the simulator. The session's commissions and FX fees, summed over
    traders, must equal those of the simulator's market fills.
    """
    symbols = {i: s for s, i in instrument_ids.items()}
    if len(symbols) != len(instrument_ids):
        raise ValueError("instrument ids are not unique")
    by_day: dict[date, list[LineDraft]] = defaultdict(list)
    for entry in entries:
        by_day[entry.entry_date] += entry.lines
    books = {t: {p.session: p for p in ps} for t, ps in result.trader_equity.items()}
    balances: dict[str, dict[str, Decimal]] = {t: {} for t in (*sorted(books), UNALLOCATED)}
    fills: dict[date, list[Fill]] = defaultdict(list)
    for f in result.fills:
        fills[f.session].append(f)
    pool, pool_flows = result.start_unallocated_sek, result.flows(UNALLOCATED)
    with _pinned():
        for point in result.equity_curve:
            day = point.session
            pool += pool_flows.get(day, _ZERO)
            total: dict[str, Decimal] = {}
            costs: dict[str, Decimal] = {}
            for line in by_day.pop(day, ()):
                acc = line.account
                if acc.trader_id not in balances:
                    raise ReconciliationError(
                        f"{result.run_id} {day} {acc.trader_id} {acc.kind} {acc.currency}: "
                        f"ledger {line.amount}, but the trader has no book"
                    )
                _fold(balances[acc.trader_id], costs, line, symbols)
            for trader, balance in balances.items():
                if trader == UNALLOCATED:
                    expected = {f"cash {BASE_CURRENCY}": pool}
                else:
                    expected = _state(books[trader][day])
                _compare(f"{result.run_id} {day} {trader}", balance, expected, "book")
                for account, value in balance.items():
                    _add(total, account, value)
            total, state = total | costs, _state(point) | _costs(fills[day])
            _compare(f"{result.run_id} {day} all traders", total, state, "simulator")
    for day, lines in sorted(by_day.items()):
        acc = lines[0].account
        raise ReconciliationError(
            f"{result.run_id} {day} {acc.trader_id} {acc.kind} {acc.currency}: "
            f"ledger {lines[0].amount}, but not a session of the run"
        )


def _add(table: dict[str, Decimal], account: str, value: Decimal) -> None:
    table[account] = table.get(account, _ZERO) + value


def _fold(
    balance: dict[str, Decimal],
    costs: dict[str, Decimal],
    line: LineDraft,
    symbols: Mapping[int, str],
) -> None:
    acc = line.account
    if acc.instrument_id is not None and line.quantity is not None:
        symbol = symbols.get(acc.instrument_id, f"instrument {acc.instrument_id}")
        _add(balance, f"position {symbol}", line.quantity)
    elif acc.kind == "cash":
        _add(balance, f"cash {acc.currency}", line.amount)
    elif acc.kind in ("commissions", "fx_costs"):
        _add(costs, f"{acc.kind} {acc.currency}", line.amount)


def _costs(fills: Iterable[Fill]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for f in fills:
        _add(out, f"commissions {f.costs.currency}", f.costs.commission)
        # the FX fee is in SEK by design, whatever the fill currency
        _add(out, f"fx_costs {BASE_CURRENCY}", f.costs.fx_fee)
    return out


def _state(point: EquityPoint) -> dict[str, Decimal]:
    cash = {f"cash {c}": v for c, v in point.cash.items()}
    return cash | {f"position {s}": q for s, q in point.positions.items()}


def _compare(
    where: str, posted: Mapping[str, Decimal], expected: Mapping[str, Decimal], what: str
) -> None:
    for account in sorted(set(posted) | set(expected)):
        a, b = posted.get(account, _ZERO), expected.get(account, _ZERO)
        if a != b:
            raise ReconciliationError(f"{where} {account}: ledger {a}, {what} {b}")
