"""Seeded property tests: funding + attribution + cent splits + ledger postings."""

import random
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from typing import Literal

import pytest

from tradingbot.backtest.costs import (
    CommissionRule,
    CostConfig,
    FillCosts,
    FxFeeConfig,
    SlippageConfig,
    fill_costs,
)
from tradingbot.backtest.sim_broker import SimBroker
from tradingbot.coordinator import (
    Execution,
    Funding,
    TraderOrder,
    TraderPart,
    attribute,
    fund,
    net_orders,
    split_internal,
    split_market,
)
from tradingbot.domain.market import Instrument
from tradingbot.domain.side import Side
from tradingbot.ledger.posting_trade import Conversion, PositionState, post_fill

CENT = D("0.01")
MICS = {"XSTO": "SEK", "XETR": "EUR", "XLON": "GBP"}
INST = {
    "S1": ("XSTO", "SEK"),
    "S2": ("XSTO", "SEK"),
    "E1": ("XETR", "EUR"),
    "E2": ("XETR", "EUR"),
    "G1": ("XLON", "GBP"),
}


def config(r: random.Random) -> CostConfig:
    free = r.random() < 0.4  # no costs: only the reserve absorbs the cent splits

    def rule(ccy: str) -> CommissionRule:
        cap = r.choice([None, D("0.01")])
        return CommissionRule(
            currency=ccy,
            rate=D(0) if free else r.choice([D(0), D("0.0005"), D("0.002")]),
            minimum=D(0) if free else r.choice([D(0), D("3"), D("10")]),
            max_rate=cap,
        )

    return CostConfig(
        commission={m: rule(c) for m, c in MICS.items()},
        slippage=SlippageConfig(default_bps=D(0 if free else r.choice([0, 7, 10, 50]))),
        fx=FxFeeConfig(
            rate=D(0) if free else r.choice([D(0), D("0.00002"), D("0.001")]),
            minimum_sek=D(0 if free else r.choice([0, 20])),
        ),
    )


class Case:
    def __init__(self, seed: int, n_traders: int | None = None) -> None:
        r = random.Random(seed)
        self.cfg = config(r)
        traders = [f"t{i}" for i in range(n_traders or r.randint(1, 5))]
        symbols = r.sample(sorted(INST), r.randint(1, 5))
        self.fx = {s: D(1) if INST[s][1] == "SEK" else D(r.randint(80000, 150000)) / 10000
                   for s in symbols}  # fmt: skip
        lo, hi = r.choice([(500, 50000), (50000, 5000000)])  # opens 0.05-5 or 5-500
        self.opens = {s: D(r.randint(lo, hi)) / D(10000) for s in symbols}
        size = r.choice([5, 50, 2000])
        self.orders = [
            TraderOrder(t, s, D(q))
            for s in symbols
            for t in traders
            if r.random() < 0.7 and (q := r.randint(-size, size))
        ]
        # some net sales worth just about the 20 SEK fee, where one seller's part may pay nothing
        for n in net_orders(self.orders).net_orders:
            if n.side is Side.SELL and INST[n.symbol][1] != "SEK" and r.random() < 0.3:
                dust = D(r.randint(2000, 2080)) / 100 / (n.quantity * self.fx[n.symbol])
                self.opens[n.symbol] = max(D("0.05"), dust.quantize(D("0.0001")))
        # buys planned near what the trader can pay, so that funding binds often
        self.cash: dict[str, D] = {}
        for t in traders:
            need = sum(
                (o.delta * self.opens[o.symbol] * self.fx[o.symbol]
                 for o in self.orders if o.trader_id == t), D(0))  # fmt: skip
            part = D(r.choice([0, 50, 98, 100, 101, 110])) / 100
            self.cash[t] = max(D(0), need * part).quantize(CENT)
        net = net_orders(self.orders).net_orders
        self.dropped = tuple(n.symbol for n in net if r.random() < 0.1)
        self.approved = {n.symbol: n.quantity for n in net if n.symbol not in self.dropped}

    def price(self, symbol: str, side: Side, quantity: D) -> FillCosts:
        mic, ccy = INST[symbol]
        return fill_costs(
            side, quantity=quantity, ref_price=self.opens[symbol], mic=mic, currency=ccy,
            fx_rate_sek=self.fx[symbol], cfg=self.cfg,
        )  # fmt: skip

    def fund(self) -> Funding:
        return fund(
            self.orders, approved=self.approved, dropped=self.dropped, blocked=(), no_bar=(),
            opens=self.opens, fx=self.fx, instruments=INST, cash_sek=self.cash,
            cost_config=self.cfg,
        )  # fmt: skip

    def broker(self) -> SimBroker:
        insts = {
            s: Instrument(s, "SE0000108656", INST[s][0], INST[s][1]) for s in self.opens
        }  # fmt: skip
        broker = SimBroker(insts, self.cfg, sum(self.cash.values(), D(0)) or CENT)
        if not sum(self.cash.values()):
            broker._cash["SEK"] = D(0)
        for o in self.orders:
            if o.delta < 0:
                broker._positions[o.symbol] = broker.quantity(o.symbol) - o.delta
        return broker


def test_one_trader_equals_sim_broker() -> None:
    reduced = 0
    for seed in range(400):
        c = Case(seed, 1)
        c.dropped, c.approved = (), {o.symbol: abs(o.delta) for o in c.orders}
        f = c.fund()
        broker = c.broker()
        want: dict[str, D] = {}
        for n in net_orders(c.orders).net_orders:
            out = broker.execute_order(
                n.symbol, n.side, n.quantity, open_price=c.opens[n.symbol], fx_rate=c.fx[n.symbol]
            )
            reduced += out.reduced
            if out.costs is not None:
                want[n.symbol] = out.costs.quantity * (1 if n.side is Side.BUY else -1)
        assert {o.symbol: o.delta for o in f.plan.trader_orders} == want, seed
    assert reduced > 30  # the test is not vacuous


def check_sums(parts: tuple[TraderPart, ...], n: D, k: D, s: D, f: D, price: D) -> None:
    assert sum(p.notional for p in parts) == n
    assert sum(p.commission for p in parts) == k
    assert sum(p.sek for p in parts) == s
    assert sum(p.fx_fee_sek or D(0) for p in parts) == f
    for p in parts:
        assert abs(p.notional - (price * p.quantity).quantize(CENT, ROUND_HALF_UP)) <= CENT


def post(part: TraderPart, price: D, currency: str, fx: D, pos: PositionState) -> D:
    """Post the part; returns the signed SEK cash change, checking no foreign cash remains."""
    side: Literal["buy", "sell"] = "buy" if part.side is Side.BUY else "sell"
    conversion = None if currency == "SEK" else Conversion(part.sek, part.foreign, part.fx_fee_sek)
    out = post_fill(
        trader_id=part.trader_id, instrument_id=1, side=side, quantity=part.quantity,
        price=price, notional=part.notional, commission=part.commission, currency=currency,
        fx_rate_sek=fx, position=pos, day=date(2024, 1, 2), source="backtest",
        conversion=conversion,
    )  # fmt: skip
    cash: dict[str, D] = defaultdict(D)
    for entry in out.posting.entries:
        for ln in entry.lines:
            if ln.account.kind == "cash":
                cash[ln.currency] += ln.amount
    assert all(v == 0 for ccy, v in cash.items() if ccy != "SEK")
    return cash["SEK"]


@pytest.mark.parametrize("block", range(6))
def test_funded_plan_is_payable_and_postable(block: int) -> None:
    seen: dict[str, int] = defaultdict(int)
    for seed in range(1000 + 250 * block, 1250 + 250 * block):
        c = Case(seed)
        f = c.fund()
        costs = {n.symbol: c.price(n.symbol, n.side, n.quantity) for n in f.plan.net_orders}
        cash = dict(c.cash)
        fills = attribute(
            f.plan,
            {
                s: Execution(c.opens[s], k.quantity, k.fill_price, k.commission, k.fx_fee)
                if (k := costs.get(s))
                else Execution(c.opens[s])
                for s in f.plan.crossed
            },
        )
        for s in f.plan.crossed:
            ccy = INST[s][1]
            mine = [x for x in fills if x.symbol == s]
            batches: list[tuple[D, tuple[TraderPart, ...]]] = []
            crosses = {
                side: {
                    x.trader_id: x.internal_quantity
                    for x in mine
                    if x.side is side and x.internal_quantity
                }
                for side in Side
            }
            if crosses[Side.BUY]:
                parts = split_internal(
                    crosses[Side.BUY], crosses[Side.SELL], open_price=c.opens[s],
                    fx_rate_sek=c.fx[s], currency=ccy,
                )  # fmt: skip
                for side in Side:
                    half = tuple(p for p in parts if p.side is side)
                    n = sum((p.notional for p in half), D(0))
                    sek = (n * c.fx[s]).quantize(CENT, ROUND_HALF_UP)
                    check_sums(half, n, D(0), sek, D(0), c.opens[s])
                batches.append((c.opens[s], parts))
                seen["internal"] += 1
            if s in costs:
                k = costs[s]
                parts = split_market(
                    k.side, {x.trader_id: x.market_quantity for x in mine if x.market_quantity},
                    notional=k.notional, commission=k.commission, sek_equiv=k.sek_equiv,
                    fx_fee_sek=k.fx_fee, currency=ccy,
                )  # fmt: skip
                check_sums(parts, k.notional, k.commission, k.sek_equiv, k.fx_fee, k.fill_price)
                assert {p.trader_id: p.commission for p in parts} == {
                    x.trader_id: x.commission for x in mine if x.market_quantity
                }
                batches.append((k.fill_price, parts))
                seen[f"market {k.side.value} {ccy}"] += 1
            for price, parts in batches:
                for p in parts:
                    # a holder with exactly the needed shares or more, at some cost basis
                    pos = PositionState(p.quantity + 1, D("1000.00"))
                    cash[p.trader_id] += post(p, price, ccy, c.fx[s], pos)
        assert all(v >= 0 for v in cash.values()), (seed, cash)
        broker = c.broker()
        for order in f.plan.net_orders:
            out = broker.execute_order(
                order.symbol,
                order.side,
                order.quantity,
                open_price=c.opens[order.symbol],
                fx_rate=c.fx[order.symbol],
            )
            assert out.costs is not None and not out.reduced, seed
        assert broker.cash["SEK"] == sum(cash.values())
        seen["reduced"] += bool(f.reductions)
        seen["no proceeds"] += bool(f.no_proceeds)
    for kind in ("internal", "reduced", "no proceeds", "market BUY SEK",
                 "market SELL SEK", "market BUY EUR",
                 "market SELL EUR", "market BUY GBP", "market SELL GBP"):  # fmt: skip
        assert seen[kind] > 4, (kind, dict(seen))
