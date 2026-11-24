"""Pure funding at the fill open: reduce trader orders to what each trader can pay.

The market order of a symbol never flips side and never exceeds the approved quantity.
Trades are priced conservatively: every trader leg as if it were a standalone market fill
at the open, with a SEK reserve when several traders share the symbol. The design is in
docs/design/multi-trader.md ("Funding"). No database, broker or clock.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Context, Decimal, localcontext

from tradingbot.backtest.costs import CostConfig, FillCosts, NoProceedsError, fill_costs
from tradingbot.coordinator.attribution import Execution, attribute, largest_remainder
from tradingbot.coordinator.plan import Plan, TraderOrder, check_money, net_orders
from tradingbot.coordinator.splits import NoAmountError, split_market
from tradingbot.domain.side import Side

_ZERO = Decimal(0)
# Per trader leg, covers cent splits of a shared symbol. Sufficient only for currencies up to
# about 25 SEK per unit, so the engine's assert that every trader's cash >= 0 is mandatory.
_RESERVE_SEK = Decimal("1.00")


@dataclass(frozen=True)
class Reduction:
    """A trader order cut at the open; both quantities are signed shares."""

    trader_id: str
    symbol: str
    requested: Decimal
    funded: Decimal


@dataclass(frozen=True)
class Funding:
    """`plan.net_orders` are the market orders to execute, sells before buys.

    Symbols in `dropped` (by risk) and `no_proceeds` (a sale that pays nothing in SEK, in total
    or for one seller) have no market order; their internal
    crosses stay in the plan. `deferred` are the untouched orders of symbols without a bar.
    """

    plan: Plan
    dropped: tuple[str, ...]
    no_proceeds: tuple[str, ...]
    reductions: tuple[Reduction, ...]
    deferred: tuple[TraderOrder, ...]


@dataclass(frozen=True)
class _Symbol:
    """One symbol at the open: planned shares per trader and its market limit."""

    open_price: Decimal
    fx: Decimal
    mic: str
    currency: str
    cfg: CostConfig
    buys: Mapping[str, int]
    sells: Mapping[str, int]
    approved: int  # shares the market order may have; 0 = internal crosses only

    @property
    def net_sell(self) -> bool:
        return sum(self.sells.values()) > sum(self.buys.values())

    @property
    def reserve(self) -> Decimal:
        return _RESERVE_SEK if len(self.buys) + len(self.sells) >= 2 else _ZERO

    def costs(self, side: Side, quantity: int) -> FillCosts:
        return fill_costs(
            side,
            quantity=quantity,
            ref_price=self.open_price,
            mic=self.mic,
            currency=self.currency,
            fx_rate_sek=self.fx,
            cfg=self.cfg,
        )

    def proceeds(self, quantity: int) -> Decimal:
        try:
            return self.costs(Side.SELL, quantity).net_sek - self.reserve
        except NoProceedsError:
            return -self.reserve

    def outflow(self, quantity: int) -> Decimal:
        return self.reserve - self.costs(Side.BUY, quantity).net_sek

    def affordable(self, quantity: int, funds: Decimal) -> int:
        """Largest q <= quantity whose outflow fits (outflow never falls with q)."""
        if quantity == 0 or self.outflow(quantity) <= funds:
            return quantity
        lo, hi = 0, quantity
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if self.outflow(mid) <= funds else (lo, mid - 1)
        return lo

    def match(self, b: Mapping[str, int]) -> tuple[dict[str, int], dict[str, int]]:
        """Buys (cut to the crossed shares without a market order) and seller quantities."""
        total, planned_sells = sum(b.values()), sum(self.sells.values())
        crossed = min(total, planned_sells)
        buys = dict(b)
        if not self.approved and total:
            buys = largest_remainder(crossed, b)
        sold = crossed + (self.approved if self.net_sell else 0)
        return buys, largest_remainder(sold, self.sells) if self.sells else {}


def fund(
    trader_orders: Sequence[TraderOrder],
    *,
    approved: Mapping[str, Decimal],
    dropped: Collection[str],
    blocked: Collection[str],
    no_bar: Collection[str],
    opens: Mapping[str, Decimal],
    fx: Mapping[str, Decimal],
    instruments: Mapping[str, tuple[str, str]],
    cash_sek: Mapping[str, Decimal],
    cost_config: CostConfig,
) -> Funding:
    """Reduce `trader_orders` to a funded plan at the fill open.

    Every symbol with a net order must be in exactly one of `approved` (symbol -> the net
    quantity), `dropped` (rules 7/8) or `blocked` (rule 6). `opens` are raw opens and `fx`
    SEK per unit on the fill day, `instruments` maps symbol -> (mic, currency), `cash_sek`
    is each trader's SEK cash. Dropped orders without a bar are not deferred.
    """
    planned = net_orders(trader_orders)
    _check_risk_info(planned, approved, dropped, blocked)
    active = [
        o for o in planned.trader_orders if o.symbol not in blocked and o.symbol not in no_bar
    ]
    with localcontext(Context(prec=28)):  # independent of the caller's context
        symbols = _symbols(active, approved, opens, fx, instruments, cost_config)
        traders = sorted({o.trader_id for o in active})
        for t in traders:
            if t not in cash_sek:
                raise ValueError(f"no cash given for {t}")
            check_money(f"cash_sek of {t}", cash_sek[t], positive=False)
        # Every extra pass takes the approval of at least one symbol.
        for _ in range(len(symbols) + 1):
            buys, sells = _solve(symbols, traders, cash_sek)
            funded = [
                TraderOrder(o.trader_id, o.symbol, Decimal(q))
                for o in active
                if (q := buys[o.symbol].get(o.trader_id, 0) - sells[o.symbol].get(o.trader_id, 0))
            ]
            unpayable = [s for s, sym in symbols.items() if _unpayable(s, sym, funded)]
            if not unpayable:
                break
            for s in unpayable:
                symbols[s] = replace(symbols[s], approved=0)
        else:
            raise RuntimeError("funding did not settle: a symbol stayed unpayable")
    no_proceeds = [s for s in sorted(approved) if s in symbols and not symbols[s].approved]

    check_funded(active, funded, {s: Decimal(v.approved) for s, v in symbols.items()})
    by_key = {(o.trader_id, o.symbol): o.delta for o in funded}
    reductions = [
        Reduction(o.trader_id, o.symbol, o.delta, by_key.get((o.trader_id, o.symbol), _ZERO))
        for o in active
        if by_key.get((o.trader_id, o.symbol)) != o.delta
    ]
    return Funding(
        net_orders(funded),
        tuple(sorted(dropped)),
        tuple(no_proceeds),
        tuple(reductions),
        tuple(
            o
            for o in planned.trader_orders
            if o.symbol in no_bar and o.symbol not in blocked and o.symbol not in dropped
        ),
    )


def _check_risk_info(
    planned: Plan,
    approved: Mapping[str, Decimal],
    dropped: Collection[str],
    blocked: Collection[str],
) -> None:
    net = {n.symbol: n.quantity for n in planned.net_orders}
    for symbol in sorted(set(net) | set(approved) | set(dropped) | set(blocked)):
        given = (symbol in approved) + (symbol in dropped) + (symbol in blocked)
        # a fully crossed symbol has no net order but may be blocked
        known = planned.crossed if symbol in blocked else net
        if symbol not in known or given != 1:
            raise ValueError(f"{symbol}: need exactly one risk outcome for a net order")
        if symbol in approved:
            quantity = check_money(f"approved {symbol}", approved[symbol], positive=True)
            if quantity != quantity.to_integral_value():
                raise ValueError(f"{symbol}: approved {quantity} is not a whole number")
            if quantity != net[symbol]:
                raise ValueError(f"{symbol}: approved {quantity}, net order {net[symbol]}")


def _symbols(
    active: Sequence[TraderOrder],
    approved: Mapping[str, Decimal],
    opens: Mapping[str, Decimal],
    fx: Mapping[str, Decimal],
    instruments: Mapping[str, tuple[str, str]],
    cfg: CostConfig,
) -> dict[str, _Symbol]:
    out: dict[str, _Symbol] = {}
    for symbol in sorted({o.symbol for o in active}):
        if symbol not in opens or symbol not in fx or symbol not in instruments:
            raise ValueError(f"no open, FX rate or instrument for {symbol}")
        mic, currency = instruments[symbol]
        buys = {o.trader_id: int(o.delta) for o in active if o.symbol == symbol and o.delta > 0}
        sells = {o.trader_id: -int(o.delta) for o in active if o.symbol == symbol and o.delta < 0}
        limit = int(approved.get(symbol, _ZERO))
        sym = _Symbol(opens[symbol], fx[symbol], mic, currency, cfg, buys, sells, limit)
        if sym.net_sell and limit:
            try:
                sym.costs(Side.SELL, limit)
            except NoProceedsError:
                sym = replace(sym, approved=0)
        out[symbol] = sym
    return out


def _unpayable(symbol: str, sym: _Symbol, funded: Sequence[TraderOrder]) -> bool:
    """Whether a net-sell market order leaves some seller's part without SEK proceeds."""
    if not sym.net_sell or not sym.approved:
        return False
    k = sym.costs(Side.SELL, sym.approved)
    plan = net_orders([o for o in funded if o.symbol == symbol])
    execution = Execution(sym.open_price, k.quantity, k.fill_price, k.commission, k.fx_fee)
    fills = attribute(plan, {symbol: execution})
    try:
        parts = split_market(
            Side.SELL,
            {x.trader_id: x.market_quantity for x in fills if x.market_quantity},
            notional=k.notional,
            commission=k.commission,
            sek_equiv=k.sek_equiv,
            fx_fee_sek=k.fx_fee,
            currency=sym.currency,
        )
    except NoAmountError:
        return True
    return any(p.sek - (p.fx_fee_sek or _ZERO) <= 0 for p in parts)


def _solve(
    symbols: Mapping[str, _Symbol], traders: Sequence[str], cash_sek: Mapping[str, Decimal]
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """Fixed point of matching and funding; buys only fall, so the loop ends."""
    buys = {s: dict(sym.buys) for s, sym in symbols.items()}
    while True:
        before = {s: dict(b) for s, b in buys.items()}
        sells: dict[str, dict[str, int]] = {}
        for s, sym in symbols.items():
            buys[s], sells[s] = sym.match(buys[s])
        for t in traders:
            funds = cash_sek[t]
            for s, sym in symbols.items():
                if quantity := sells[s].get(t, 0):
                    funds += sym.proceeds(quantity)
            for s, sym in symbols.items():  # sorted by symbol
                if t not in buys[s]:
                    continue
                buys[s][t] = q = sym.affordable(buys[s][t], funds)
                if q:
                    funds -= sym.outflow(q)
        if buys == before:
            return buys, sells


def check_funded(
    planned: Sequence[TraderOrder],
    funded: Sequence[TraderOrder],
    approved: Mapping[str, Decimal],
) -> None:
    """Raise if funding grew or flipped an order, or exceeds an approved market quantity."""
    want = {(o.trader_id, o.symbol): o.delta for o in planned}
    for o in funded:
        delta = want.get((o.trader_id, o.symbol), _ZERO)
        if o.delta * delta <= 0:
            raise RuntimeError(f"{o.symbol}: funded order of {o.trader_id} was not planned")
        if abs(o.delta) > abs(delta):
            what = "buy grew" if delta > 0 else "sale beyond planned"
            raise RuntimeError(f"{o.symbol}: {what} for {o.trader_id}: {o.delta} vs {delta}")
    side = {n.symbol: n.side for n in net_orders(planned).net_orders}
    for n in net_orders(funded).net_orders:
        if side.get(n.symbol) is not n.side:
            raise RuntimeError(f"{n.symbol}: funding flipped the market order to {n.side.value}")
        limit = approved.get(n.symbol, _ZERO)
        if n.quantity > limit:
            raise RuntimeError(f"{n.symbol}: market order {n.quantity} exceeds approved {limit}")
