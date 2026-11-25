"""Metrics and report values of a multi-trader run (pure). See docs/design/backtest.md."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Context, Decimal, localcontext

from tradingbot.backtest.costs import FillCosts
from tradingbot.backtest.engine import EquityPoint, Fill, NoteReason
from tradingbot.backtest.fx import BASE_CURRENCY
from tradingbot.backtest.metrics import Metrics, curve_metrics, low_capital_sessions
from tradingbot.backtest.multi_types import FundedBuys, MultiResult, TraderFillPart
from tradingbot.coordinator.attribution import largest_remainder, to_cents
from tradingbot.domain.side import Side
from tradingbot.risk import RiskAction, RiskRule

_CENT = Decimal("0.01")
_ZERO = Decimal(0)


@dataclass(frozen=True)
class TraderReport:
    metrics: Metrics | None  # from the first close with capital; None without any
    funding: FundedBuys
    shortfall_share: Decimal | None  # unfunded part of requested buys; None without requests
    reduced_buys: int  # buy orders cut for cash
    skipped_buys: int  # buy orders cut to nothing for cash
    dropped_after_split_sells: int
    disabled_on: date | None
    first_session: date | None  # of the metrics
    sessions: int
    has_flows: bool  # capital was transferred, also before the first session
    low_capital_sessions: int  # with flows: 0 < previous NAV < 100 SEK, so the return is 0
    same_window: bool  # the metrics cover the whole run, like the benchmark


@dataclass(frozen=True)
class MultiReport:
    system: Metrics
    traders: Mapping[str, TraderReport]
    risk_decisions: Mapping[tuple[RiskRule, RiskAction], int]  # only those that occurred
    system_tripped_on: date | None
    unpaid_releasers: tuple[str, ...]  # traders that still owe after the last close


def report_run(result: MultiResult, *, risk_free_annual: Decimal = _ZERO) -> MultiReport:
    """System metrics use the real market orders and see no flows (transfers are internal).

    Trader metrics use the attributed parts and are flow-adjusted.
    """
    curve = result.equity_curve
    if curve[0].positions or set(curve[0].cash) != {BASE_CURRENCY}:
        raise ValueError(f"{result.run_id}: the first equity point is not pre-trade")
    fills = trader_fills(result)
    notes = Counter((n.trader_id, n.note.reason, n.note.side) for n in result.order_notes)
    traders: dict[str, TraderReport] = {}
    for t in result.trader_equity:
        (points, flows), funding = funded_curve(result, t), result.funding[t]
        traders[t] = TraderReport(
            metrics=curve_metrics(
                points,
                fills[t],
                points[0].total_value_sek,
                risk_free_annual=risk_free_annual,
                flows=flows,
            )
            if points
            else None,
            funding=funding,
            shortfall_share=_shortfall(funding),
            reduced_buys=notes[t, NoteReason.REDUCED_FOR_CASH, Side.BUY],
            skipped_buys=notes[t, NoteReason.SKIPPED_NO_CASH, Side.BUY],
            dropped_after_split_sells=notes[t, NoteReason.DROPPED_AFTER_SPLIT, Side.SELL],
            disabled_on=result.trips.traders.get(t),
            first_session=points[0].session if points else None,
            sessions=len(points),
            has_flows=bool(result.flows(t)),
            low_capital_sessions=low_capital_sessions(
                [(p.session, p.total_value_sek) for p in points], flows
            ),
            same_window=len(points) == len(curve),
        )
    counts = Counter((d.rule, d.action) for x in result.risk_runs for d in x.decisions)
    return MultiReport(
        system=curve_metrics(
            curve, result.fills, curve[0].total_value_sek, risk_free_annual=risk_free_annual
        ),
        traders=traders,
        risk_decisions=dict(counts),
        system_tripped_on=result.trips.system,
        unpaid_releasers=tuple(t for t, due in result.dues.items() if due > 0),
    )


def funded_curve(
    result: MultiResult, trader: str
) -> tuple[tuple[EquityPoint, ...], dict[date, Decimal]]:
    """The trader's points from its first close with capital, and its later flows."""
    every = result.trader_equity[trader]
    points = every[next((i for i, p in enumerate(every) if p.total_value_sek), len(every)) :]
    flows = result.flows(trader)
    return points, {d: x for d, x in flows.items() if points and d > points[0].session}


def _shortfall(f: FundedBuys) -> Decimal | None:
    with localcontext(Context(prec=28)):
        return (f.requested - f.funded) / f.requested if f.requested else None


def trader_fills(result: MultiResult) -> dict[str, list[Fill]]:
    """Each trader's market and internal parts as fills; a part is one trade.

    The slippage of a market order is split by market shares in cents, like its commission. An
    internal part has no costs but counts in traded value, at the open.
    """
    orders = {(f.session, f.symbol): f for f in result.fills}
    parts: dict[tuple[date, str], list[TraderFillPart]] = {key: [] for key in orders}
    out: dict[str, list[Fill]] = {t: [] for t in result.trader_equity}
    for p in result.trader_fills:
        if p.kind == "market":
            parts[p.session, p.symbol].append(p)
    slippage = {k: _slippage(orders[k].costs, v) for k, v in parts.items()}
    for p in result.trader_fills:
        tid, key = p.part.trader_id, (p.session, p.symbol)
        ref, slip = (
            (orders[key].costs.ref_price, slippage[key][tid])
            if p.kind == "market"
            else (p.price, _ZERO)
        )
        out[tid].append(
            Fill(p.session, p.symbol, p.part.side, p.part.quantity, _costs(p, ref, slip))
        )
    return out


def _slippage(costs: FillCosts, parts: Iterable[TraderFillPart]) -> dict[str, Decimal]:
    shares = {p.part.trader_id: int(p.part.quantity) for p in parts}
    cents = largest_remainder(to_cents("slippage", costs.slippage_cost), shares, capped=False)
    return {t: c * _CENT for t, c in cents.items()}


def _costs(p: TraderFillPart, ref_price: Decimal, slippage: Decimal) -> FillCosts:
    x = p.part
    sign = 1 if x.side is Side.BUY else -1
    fee = x.fx_fee_sek or _ZERO
    with localcontext(Context(prec=28)):
        return FillCosts(
            side=x.side,
            quantity=x.quantity,
            currency=p.currency,
            ref_price=ref_price,
            fill_price=p.price,
            notional=x.notional,
            ref_notional=x.notional - sign * slippage,
            slippage_cost=slippage,
            commission=x.commission,
            commission_currency=p.currency,
            converted_ccy=x.foreign,
            sek_equiv=x.sek,
            fx_fee=fee,
            net_cash={BASE_CURRENCY: -sign * x.sek - fee},
        )
