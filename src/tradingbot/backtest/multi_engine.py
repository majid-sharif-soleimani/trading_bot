"""Deterministic day-by-day multi-trader backtest engine, pure and in memory.

Every session: corporate actions, funded fills at the open, close valuation and
reconciliation, then risk, decisions and one netted plan for the next open. With one
trader, share 1 and limits that never bind, it equals `run_backtest`.
See docs/design/multi-trader.md and docs/design/backtest.md.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Context, Decimal, localcontext
from types import MappingProxyType

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.costs import CostConfig, FillCosts
from tradingbot.backtest.engine import (
    CashEvent,
    CashEventKind,
    Decision,
    EquityPoint,
    Fill,
    NoteReason,
    check_inputs,
    decision_sessions,
    equity_point,
    fill_rate,
    index_actions,
    rate_fn,
    scale_shares,
)
from tradingbot.backtest.fx import BASE_CURRENCY, FxTable
from tradingbot.backtest.multi_books import Books, Index
from tradingbot.backtest.multi_fills import add_buys, order_note, trader_parts, unfilled_notes
from tradingbot.backtest.multi_types import (
    EngineTrader,
    FundedBuys,
    MultiResult,
    RiskRun,
    RiskStage,
    TraderCashEvent,
    TraderDecision,
    TraderFillPart,
    TraderNote,
    Trips,
)
from tradingbot.backtest.sim_broker import SimBroker
from tradingbot.coordinator import (
    NetOrder,
    TraderInput,
    TraderOrder,
    fund,
    hold_back,
    net_orders,
    plan_orders,
)
from tradingbot.coordinator.attribution import largest_remainder, to_cents
from tradingbot.domain.market import Bar, FxRate, Instrument
from tradingbot.risk import (
    RiskConfig,
    RiskDecision,
    SystemStatus,
    TargetCheck,
    TraderRiskInput,
    check_orders,
    check_targets,
)
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio

_CENT = Decimal("0.01")
_ZERO = Decimal(0)
_LEDGER_SCALE = 10**8  # ledger quantities have at most 8 decimals


@dataclass(frozen=True)
class _Pending:
    order: TraderOrder
    noted: bool = False  # a deferral is noted once
    held: Decimal = _ZERO  # shares of a clipped sell that wait for the next close

    @property
    def today(self) -> TraderOrder:
        """The part for the next open; may be zero shares."""
        return replace(self.order, delta=self.order.delta + self.held)


def run_multi_backtest(
    *,
    traders: Sequence[EngineTrader],
    risk_config: RiskConfig,
    run_id: str,
    instruments: Sequence[Instrument],
    bars: Mapping[str, Sequence[Bar]],
    fx_rates: Sequence[FxRate],
    sessions: Sequence[date],
    start: date,
    end: date,
    initial_cash_sek: Decimal,
    cost_config: CostConfig,
    corporate_actions: Mapping[str, CorporateActions] | None = None,
    data_snapshot: str = "",
) -> MultiResult:
    days, by_symbol = check_inputs(instruments, bars, sessions, start, end)
    if not days:
        raise ValueError("no sessions in the window")
    if not run_id:
        raise ValueError("run_id must not be empty")
    if initial_cash_sek != initial_cash_sek.quantize(_CENT):
        raise ValueError("initial cash must be in whole cents")
    ids = [t.trader_id for t in traders]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("trader ids must be non-empty and unique")
    for t in traders:
        if unknown := sorted(set(t.symbols) - set(by_symbol)):
            raise ValueError(f"{t.trader_id}: unknown symbols {unknown}")
    run = _Run(
        traders=sorted(traders, key=lambda t: t.trader_id),
        risk_config=risk_config,
        run_id=run_id,
        instruments=by_symbol,
        bars=bars,
        fx=FxTable(fx_rates),
        days=days,
        capital=initial_cash_sek,
        cost_config=cost_config,
    )
    dividends, splits = index_actions(corporate_actions or {}, days)
    for day in days:
        for div in dividends.get(day, ()):
            run.dividend(day, div)
        for spl in splits.get(day, ()):
            run.split(day, spl)
        run.fill(day)
        navs = run.close(day)
        run.decide(day, navs)
    return run.result(data_snapshot)


class _Run:
    """The state of one run; methods are the steps of a session in order."""

    def __init__(
        self,
        *,
        traders: Sequence[EngineTrader],
        risk_config: RiskConfig,
        run_id: str,
        instruments: Mapping[str, Instrument],
        bars: Mapping[str, Sequence[Bar]],
        fx: FxTable,
        days: Sequence[date],
        capital: Decimal,
        cost_config: CostConfig,
    ) -> None:
        self.traders = {t.trader_id: t for t in traders}
        self.risk_config, self.cost_config, self.run_id = risk_config, cost_config, run_id
        self.instruments, self.fx, self.last_day = instruments, fx, days[-1]
        self.mic_ccy = {s: (i.exchange, i.currency) for s, i in instruments.items()}
        self.bar_on = {s: {b.day: b for b in series} for s, series in bars.items()}
        self.trader_bars = {
            t.trader_id: {s: tuple(bars[s]) for s in sorted(t.symbols)} for t in traders
        }
        self.decide_on = {t.trader_id: decision_sessions(days, t.schedule) for t in traders}
        self.broker = SimBroker(instruments, cost_config, capital)
        self.books = Books(traders, capital, instruments)
        self.last_close: dict[str, Decimal] = {}
        # Orders for the next open, with the outcome of the last order check.
        self.pending: list[_Pending] = []
        self.approved: dict[str, NetOrder] = {}
        self.dropped: frozenset[str] = frozenset()
        self.blocked: frozenset[str] = frozenset()
        # Risk state.
        self.system_index = Index(capital)
        self.index = {t: Index(b.cash[BASE_CURRENCY]) for t, b in self.books.by_trader.items()}
        self.latched_on: date | None = None
        self.disabled_on: dict[str, date] = {}
        # Results.
        self.equity: list[EquityPoint] = []
        self.trader_equity: dict[str, list[EquityPoint]] = {t: [] for t in self.traders}
        self.fills: list[Fill] = []
        self.trader_fills: list[TraderFillPart] = []
        self.events: list[TraderCashEvent] = []
        self.notes: list[TraderNote] = []
        self.decisions: list[TraderDecision] = []
        self.risk_runs: list[RiskRun] = []
        self.funding = {t: FundedBuys() for t in self.traders}

    # --- before the open

    def dividend(self, day: date, div: Dividend) -> None:
        lots = self.books.lots(div.symbol)
        cents = to_cents("dividend", self.broker.apply_dividend(div.symbol, div.amount))
        if not cents:
            return
        ccy = self.instruments[div.symbol].currency
        shares = {t: int(q) for t, q in lots.items()}
        if shares != lots:
            raise RuntimeError(f"{self.run_key(day)}: {div.symbol} lots are not whole: {lots}")
        for tid, part in largest_remainder(cents, shares, capped=False).items():
            if part:
                amount, qty = part * _CENT, lots[tid]
                self.books.by_trader[tid].credit(ccy, amount)
                event = CashEvent(day, div.symbol, CashEventKind.DIVIDEND, ccy, amount, qty, qty)
                self.events.append(TraderCashEvent(tid, event, self.quote(div.symbol, day)))

    def split(self, day: date, spl: Split) -> None:
        symbol, prev_close = spl.symbol, self.last_close.get(spl.symbol)
        lots = self.books.lots(symbol)
        if prev_close is None:
            if lots:
                raise ValueError(f"split {symbol} {day}: no previous close")
            return
        self.last_close[symbol] = prev_close / spl.ratio  # keep valuation split-adjusted
        if lots:
            ratio = _ledger_ratio(spl)
            ccy = self.instruments[symbol].currency
            results = self.broker.apply_split_lots(symbol, spl.ratio, prev_close, lots)
            for tid, r in results.items():
                book = self.books.by_trader[tid]
                book.set_position(symbol, r.quantity_after)
                if r.cash_credit:
                    book.credit(ccy, r.cash_credit)
                event = CashEvent(
                    day,
                    symbol,
                    CashEventKind.SPLIT,
                    ccy,
                    r.cash_credit,
                    r.quantity_before,
                    r.quantity_after,
                )
                self.events.append(TraderCashEvent(tid, event, self.quote(symbol, day), ratio))
        pending: list[_Pending] = []
        for p in self.pending:
            o = p.order
            if o.symbol == symbol:
                qty = scale_shares(abs(o.delta), spl.ratio)
                if not qty:
                    self.notes.append(order_note(day, o, NoteReason.DROPPED_AFTER_SPLIT))
                    continue
                today = scale_shares(abs(p.today.delta), spl.ratio)
                p = replace(p, order=replace(o, delta=qty.copy_sign(o.delta)), held=qty - today)
            pending.append(p)
        self.pending = pending
        if (net := self.approved.get(symbol)) is not None:
            with localcontext(Context(prec=28)):
                self.approved[symbol] = replace(net, quantity=net.quantity * spl.ratio)

    # --- the open

    def fill(self, day: date) -> None:
        orders = [o for p in self.pending if (o := p.today).delta]
        plan = net_orders(orders)
        symbols = frozenset(plan.crossed)
        bars = {s: bar for s in symbols if (bar := self.bar_on[s].get(day)) is not None}
        opens = {s: bar.open for s, bar in bars.items()}
        quotes = {s: fill_rate(self.fx, self.mic_ccy[s][1], day) for s in bars}
        no_bar, blocked = symbols - set(bars), self.blocked & symbols
        approved = {
            n.symbol: n.quantity
            for n in plan.net_orders
            if n.symbol not in blocked and self.still_approved(n)
        }
        dropped = {n.symbol for n in plan.net_orders} - set(approved) - blocked
        funding = fund(
            orders,
            approved=approved,
            dropped=dropped,
            blocked=blocked,
            no_bar=no_bar,
            opens=opens,
            fx=quotes,
            instruments=self.mic_ccy,
            cash_sek={t: b.cash[BASE_CURRENCY] for t, b in self.books.by_trader.items()},
            cost_config=self.cost_config,
        )
        self.notes += unfilled_notes(
            day,
            orders,
            funding,
            blocked=blocked,
            no_bar=no_bar,
            dropped_by_risk=self.dropped,
        )
        # A market part lost to split rounding is a shortfall, a risk drop is not.
        excluded = no_bar | blocked | (dropped & self.dropped)
        add_buys(self.funding, orders, funding, excluded=excluded, opens=opens, quotes=quotes)
        costs = {n.symbol: self.execute(day, n, opens, quotes) for n in funding.plan.net_orders}
        currencies = {s: ccy for s, (_, ccy) in self.mic_ccy.items()}
        for f in trader_parts(day, funding.plan, costs, opens, quotes, currencies):
            self.books.by_trader[f.part.trader_id].trade(f.symbol, f.part)
            self.trader_fills.append(f)
        self.carry(day, {(o.trader_id, o.symbol) for o in funding.deferred})

    def still_approved(self, n: NetOrder) -> bool:
        """A split may round the netted order to more than was approved, or flip it."""
        limit = self.approved.get(n.symbol)
        return limit is not None and n.side is limit.side and n.quantity <= limit.quantity

    def execute(
        self, day: date, n: NetOrder, opens: Mapping[str, Decimal], quotes: Mapping[str, Decimal]
    ) -> FillCosts:
        out = self.broker.execute_order(
            n.symbol, n.side, n.quantity, open_price=opens[n.symbol], fx_rate=quotes[n.symbol]
        )
        if out.costs is None or out.reduced:
            raise RuntimeError(f"{self.run_key(day)}: broker did not fill the funded order {n}")
        self.fills.append(Fill(day, n.symbol, n.side, n.quantity, out.costs))
        return out.costs

    def carry(self, day: date, deferred: Collection[tuple[str, str]]) -> None:
        """Keep deferred orders, merged with their held-back shares, and other held-back shares."""
        kept: list[_Pending] = []
        for p in self.pending:
            if (p.order.trader_id, p.order.symbol) not in deferred:
                if p.held:
                    assert p.order.delta < 0  # only sells are clipped
                    kept.append(_Pending(replace(p.order, delta=-p.held)))
                continue
            if not p.noted and day != self.last_day:
                self.notes.append(order_note(day, p.today, NoteReason.DEFERRED_NO_BAR))
                p = replace(p, noted=True)
            # Nothing was sold: today's part and the held-back shares are one order again, with
            # the sum unchanged, and the next close clips it anew.
            kept.append(replace(p, held=_ZERO))
        self.pending = kept

    # --- the close

    def close(self, day: date) -> dict[str, Decimal]:
        """Carry closes, reconcile, value; returns the one NAV per trader used everywhere."""
        for symbol, bars in self.bar_on.items():
            if (bar := bars.get(day)) is not None:
                self.last_close[symbol] = bar.close
        self.books.reconcile(self.run_key(day), self.broker)
        navs = self.books.navs(self.last_close, rate_fn(self.fx, day))
        total = self.books.capital(navs)
        self.equity.append(equity_point(day, total, self.broker.cash, self.broker.positions))
        self.system_index.update(total)
        for tid, nav in navs.items():
            self.trader_equity[tid].append(self.books.by_trader[tid].point(day, nav))
            self.index[tid].update(nav)
        return navs

    def decide(self, day: date, navs: Mapping[str, Decimal]) -> None:
        """Risk, decisions and the plan for the next open (no new plan on the last session)."""
        latched, off = self.latched_on is not None, frozenset(self.disabled_on)
        selling = frozenset(self.traders) if latched else off  # tripped before today
        status = SystemStatus(
            kill_switch=False,
            reconciliation_ok=True,  # `close` raised otherwise
            data_complete=True,
            broker_connected=True,
            nav=self.system_index.nav,
            nav_peak=self.system_index.peak,
            system_tripped=latched,
        )
        capital = self.books.capital(navs)

        def check(
            weights: Mapping[str, Mapping[str, Decimal]], carried: Sequence[_Pending]
        ) -> TargetCheck:
            inputs = [
                TraderRiskInput(
                    t, w, self.index[t].nav, self.index[t].peak, navs[t], disabled=t in off
                )
                for t, w in weights.items()
            ]
            return check_targets(
                status,
                inputs,
                self.risk_config,
                held_sek=self.held_sek(day, carried),
                capital_sek=capital,
            )

        # Rules 3 and 4 cover every trader at every close, deciding or not; only then is it
        # known who decides. Without a trip this call has no effect and is not recorded.
        probe = check({t: {} for t in self.traders}, ())
        tripped = probe.system_trip and not latched
        if tripped:
            self.latched_on = day
        self.disabled_on |= dict.fromkeys(sorted(probe.newly_disabled), day)
        deciders = [
            t
            for t in self.traders
            if probe.liquidate or self.decides(day, t, t in probe.newly_disabled)
        ]
        carried = list(self.pending)
        if day != self.last_day:
            reason = NoteReason.HALT_CANCELLED if tripped else NoteReason.CANCELLED_REPLACED
            carried = self.cancel_pending(day, deciders, selling, reason)
        targets = probe
        if not probe.liquidate:
            weights = {t: self.target(day, t).weights for t in deciders}
            targets = check(weights, carried)
        self.record(day, "targets", targets.decisions)
        if targets.halted:
            raise RuntimeError(f"{self.run_key(day)}: unexpected halt of the targets")
        if day != self.last_day:
            self.plan(day, status, targets.targets, carried, navs, capital)

    def decides(self, day: date, tid: str, tripped_today: bool) -> bool:
        if tid in self.disabled_on:  # today's trip, then every session until flat
            return tripped_today or bool(self.books.by_trader[tid].positions)
        return day in self.decide_on[tid]

    def target(self, day: date, tid: str) -> TargetPortfolio:
        if tid in self.disabled_on:
            return TargetPortfolio({})
        snapshot = MarketSnapshot(day, self.trader_bars[tid])
        positions = PositionsView(dict(sorted(self.books.by_trader[tid].positions.items())))
        target = self.traders[tid].strategy.target_weights(day, snapshot, positions)
        target.validate_against(snapshot)
        self.decisions.append(TraderDecision(tid, Decision(day, target)))
        return target

    def held_sek(self, day: date, carried: Iterable[_Pending]) -> dict[str, dict[str, Decimal]]:
        """SEK held per trader and symbol, counting carried buys as already filled."""
        held = {t: dict(b.positions) for t, b in self.books.by_trader.items()}
        for p in carried:
            if p.order.delta > 0:
                mine, s = held[p.order.trader_id], p.order.symbol
                mine[s] = mine.get(s, _ZERO) + p.order.delta
        with localcontext(Context(prec=28)):
            return {
                t: {s: q * self.last_close[s] * self.quote(s, day) for s, q in mine.items()}
                for t, mine in held.items()
            }

    def cancel_pending(
        self, day: date, deciders: Collection[str], selling: Collection[str], reason: NoteReason
    ) -> list[_Pending]:
        """Cancel the deciders' orders and return the carried rest.

        A trader already being sold to cash keeps its sells of symbols without a bar today:
        they cannot be replanned, and a missing bar must only defer the exit.
        """
        carried: list[_Pending] = []
        for p in self.pending:
            o = p.order
            exit_waits = o.trader_id in selling and day not in self.bar_on[o.symbol]
            if o.trader_id not in deciders or exit_waits:
                carried.append(p)
            else:
                self.notes.append(order_note(day, o, reason))
        return carried

    def plan(
        self,
        day: date,
        status: SystemStatus,
        targets: Mapping[str, TargetPortfolio],
        carried: Sequence[_Pending],
        navs: Mapping[str, Decimal],
        capital: Decimal,
    ) -> None:
        """Size the targets, net them with the carried orders and run the order check."""
        symbols = {s for t in targets for s in self.traders[t].symbols}
        prices = {s: bar.close for s in symbols if (bar := self.bar_on[s].get(day)) is not None}
        new = plan_orders(
            [
                TraderInput(t, navs[t], target, self.books.by_trader[t].positions)
                for t, target in targets.items()
            ],
            prices,
            {s: self.quote(s, day) for s in prices},
        )
        self.pending = [*carried, *(_Pending(o) for o in new.trader_orders)]
        netted = net_orders([p.order for p in self.pending], new.skipped)
        market = [n.symbol for n in netted.net_orders]
        orders = check_orders(
            status,
            netted,
            {t: b.positions for t, b in self.books.by_trader.items()},
            {s: self.last_close[s] for s in market},
            {s: self.quote(s, day) for s in market},
            self.mic_ccy,
            capital,
            self.run_key(day),
            (),
            self.cost_config,
            self.risk_config,
        )
        self.record(day, "orders", orders.decisions)
        if orders.halted:
            raise RuntimeError(f"{self.run_key(day)}: unexpected halt of the orders")
        self.approved = {a.net_order.symbol: a.net_order for a in orders.approved}
        self.dropped = frozenset(n.symbol for n in orders.dropped)
        self.blocked = orders.blocked_symbols
        net = {n.symbol: n.quantity for n in netted.net_orders}
        clipped = {s: n.quantity for s, n in self.approved.items() if n.quantity < net[s]}
        # `hold_back` is the only place that splits a clipped sell: the engine keeps its held-back
        # shares, and `_Pending.today` (order minus held) is then its part for the next open.
        _, later = hold_back(netted, clipped)
        held = {(o.trader_id, o.symbol): -o.delta for o in later}
        self.pending = [
            replace(p, held=held.get((p.order.trader_id, p.order.symbol), _ZERO))
            for p in self.pending
        ]

    # --- helpers and result

    def quote(self, symbol: str, day: date) -> Decimal:
        """SEK per unit of the instrument currency, from fixings up to `day` only."""
        return self.fx.rate_on(self.instruments[symbol].currency, day).rate

    def run_key(self, day: date) -> str:
        return f"{self.run_id}:{day}"

    def record(self, day: date, stage: RiskStage, decisions: tuple[RiskDecision, ...]) -> None:
        self.risk_runs.append(RiskRun(self.run_key(day), stage, day, decisions))

    def result(self, data_snapshot: str) -> MultiResult:
        for p in self.pending:
            self.notes.append(order_note(self.last_day, p.order, NoteReason.UNFILLED_AT_END))
        return MultiResult(
            run_id=self.run_id,
            equity_curve=tuple(self.equity),
            trader_equity=MappingProxyType({t: tuple(v) for t, v in self.trader_equity.items()}),
            unallocated_sek=self.books.unallocated,
            fills=tuple(self.fills),
            trader_fills=tuple(self.trader_fills),
            cash_events=tuple(self.events),
            order_notes=tuple(self.notes),
            decisions=tuple(self.decisions),
            risk_runs=tuple(self.risk_runs),
            funding=MappingProxyType(dict(self.funding)),
            trips=Trips(self.latched_on, MappingProxyType(dict(self.disabled_on))),
            data_snapshot=data_snapshot,
        )


def _ledger_ratio(split: Split) -> tuple[int, int]:
    """New and old shares as integers; the ledger keeps at most 8 decimals per quantity."""
    if split.ratio == 1:
        raise ValueError(f"split {split.symbol} {split.day}: ratio 1 is not a split")
    new, old = split.ratio.as_integer_ratio()
    if _LEDGER_SCALE % old:
        raise ValueError(f"split {split.symbol} {split.day}: ratio {split.ratio} not representable")
    return new, old
