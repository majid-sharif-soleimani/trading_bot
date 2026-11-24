from decimal import Decimal as D
from pathlib import Path

import pytest

from tradingbot.backtest.costs import (
    CommissionRule,
    CostConfig,
    FxFeeConfig,
    SlippageConfig,
    load_cost_config,
)
from tradingbot.coordinator import Funding, Reduction, TraderOrder, fund, net_orders
from tradingbot.coordinator.funding import check_funded

# SEK: 1 % slippage, flat commission 10. EUR at 10 SEK: 1 % slippage, flat 2 EUR, FX fee 20 SEK.
CFG = CostConfig(
    commission={
        "XSTO": CommissionRule(currency="SEK", rate=D(0), minimum=D(10)),
        "XETR": CommissionRule(currency="EUR", rate=D(0), minimum=D(2)),
    },
    slippage=SlippageConfig(default_bps=D(100)),
    fx=FxFeeConfig(rate=D(0), minimum_sek=D(20)),
)
INSTRUMENTS = {"AAA": ("XSTO", "SEK"), "BBB": ("XSTO", "SEK"), "EEE": ("XETR", "EUR")}
OPENS = {"AAA": D(100), "BBB": D(100), "EEE": D(50)}
FX = {"AAA": D(1), "BBB": D(1), "EEE": D(10)}


def o(tid: str, symbol: str, delta: int) -> TraderOrder:
    return TraderOrder(tid, symbol, D(delta))


def run(
    orders: list[TraderOrder],
    cash: dict[str, str],
    *,
    dropped: tuple[str, ...] = (),
    blocked: tuple[str, ...] = (),
    no_bar: tuple[str, ...] = (),
    opens: dict[str, D] | None = None,
    cfg: CostConfig = CFG,
) -> Funding:
    opens = opens if opens is not None else OPENS
    return fund(
        orders,
        approved={
            n.symbol: n.quantity
            for n in net_orders(orders).net_orders
            if n.symbol not in dropped and n.symbol not in blocked
        },
        dropped=dropped,
        blocked=blocked,
        no_bar=no_bar,
        opens={s: p for s, p in opens.items() if s not in no_bar},
        fx=FX,
        instruments=INSTRUMENTS,
        cash_sek={t: D(v) for t, v in cash.items()},
        cost_config=cfg,
    )


def deltas(f: Funding) -> dict[tuple[str, str], int]:
    return {(x.symbol, x.trader_id): int(x.delta) for x in f.plan.trader_orders}


def market(f: Funding) -> list[tuple[str, str, int]]:
    return [(n.symbol, n.side.value, int(n.quantity)) for n in f.plan.net_orders]


def test_one_trader_sek_buy_exact_boundary() -> None:
    # 5 x 101 + 10 = 515.00
    assert run([o("a", "AAA", 5)], {"a": "515.00"}).reductions == ()
    f = run([o("a", "AAA", 5)], {"a": "514.99"})
    assert f.reductions == (Reduction("a", "AAA", D(5), D(4)),)
    assert market(f) == [("AAA", "BUY", 4)]


def test_one_trader_eur_buy_exact_boundary() -> None:
    # 4 x 50.5 = 202 + 2 = 204 EUR -> 2040 SEK + 20 fee
    assert deltas(run([o("a", "EEE", 4)], {"a": "2060.00"})) == {("EEE", "a"): 4}
    assert deltas(run([o("a", "EEE", 4)], {"a": "2059.99"})) == {("EEE", "a"): 3}


def test_no_cash_for_one_share() -> None:
    f = run([o("a", "AAA", 1)], {"a": "110.99"})
    assert f.plan.trader_orders == () and f.reductions == (Reduction("a", "AAA", D(1), D(0)),)


def test_sale_proceeds_fund_buys_in_symbol_order() -> None:
    # sell 5 EEE: 247.50 - 2 = 245.50 EUR -> 2455 - 20 = 2435 SEK.
    # AAA 20: 2020 + 10 = 2030, left 405; BBB: 3 x 101 + 10 = 313 fits, 4 x 101 + 10 = 414 not.
    f = run([o("a", "AAA", 20), o("a", "BBB", 10), o("a", "EEE", -5)], {"a": "0"})
    assert deltas(f) == {("AAA", "a"): 20, ("BBB", "a"): 3, ("EEE", "a"): -5}
    assert market(f) == [("EEE", "SELL", 5), ("AAA", "BUY", 20), ("BBB", "BUY", 3)]


def test_two_traders_net_buy_reduced() -> None:
    # reserve 1.00 per leg: a needs 101 q + 11 <= 516 -> 5; b 10 of 10. Sell 4 internal.
    f = run([o("a", "AAA", 8), o("b", "AAA", 10), o("c", "AAA", -4)], {"a": "516", "b": "1021",
            "c": "0"})  # fmt: skip
    assert deltas(f) == {("AAA", "a"): 5, ("AAA", "b"): 10, ("AAA", "c"): -4}
    assert market(f) == [("AAA", "BUY", 11)]
    assert f.plan.crossed == {"AAA": D(4)}


def test_two_traders_net_buy_reduced_below_sells_crosses_fully() -> None:
    # a affords 3 (303 + 11 = 314): X = 3, E = 0, the seller sells only 3 (never to market).
    f = run([o("a", "AAA", 8), o("c", "AAA", -5)], {"a": "314", "c": "0"})
    assert deltas(f) == {("AAA", "a"): 3, ("AAA", "c"): -3} and market(f) == []
    assert Reduction("c", "AAA", D(-5), D(-3)) in f.reductions


def test_two_traders_net_sell_keeps_approved_quantity() -> None:
    # planned: sells 12, buys 4, approved 8. a affords 2 (202 + 11 = 213): sells = 2 + 8.
    f = run([o("a", "AAA", 4), o("c", "AAA", -12)], {"a": "213", "c": "0"})
    assert deltas(f) == {("AAA", "a"): 2, ("AAA", "c"): -10}
    assert market(f) == [("AAA", "SELL", 8)]


def test_net_sell_splits_reduced_quantity_over_sellers() -> None:
    # sells 6 + 3, buys 4 reduced to 0: E = 5 -> 3.33 / 1.67 -> 3 / 2
    f = run([o("a", "AAA", 4), o("c", "AAA", -6), o("d", "AAA", -3)], {"a": "0", "c": "0",
            "d": "0"})  # fmt: skip
    assert deltas(f) == {("AAA", "c"): -3, ("AAA", "d"): -2}
    assert market(f) == [("AAA", "SELL", 5)]


def test_fully_crossed() -> None:
    f = run([o("a", "AAA", 5), o("c", "AAA", -5)], {"a": "516", "c": "0"})
    assert f.reductions == () and market(f) == [] and f.plan.crossed == {"AAA": D(5)}
    f = run([o("a", "AAA", 5), o("c", "AAA", -5)], {"a": "515.99", "c": "0"})
    assert deltas(f) == {("AAA", "a"): 4, ("AAA", "c"): -4}


def test_reduced_internal_buy_cuts_the_sellers_own_buys() -> None:
    # c funds BBB from selling 5 AAA to a, but a affords 2: c gets 2 x 99 - 10 - 1 = 187 -> 1 BBB
    f = run([o("a", "AAA", 5), o("c", "AAA", -5), o("c", "BBB", 3)], {"a": "213", "c": "0"})
    assert deltas(f) == {("AAA", "a"): 2, ("AAA", "c"): -2, ("BBB", "c"): 1}


def test_dropped_net_buy_keeps_only_the_cross() -> None:
    # X = 4 split over buys 8 and 2 -> 3.2 / 0.8 -> 3 / 1
    f = run([o("a", "AAA", 8), o("b", "AAA", 2), o("c", "AAA", -4)],
            {"a": "9999", "b": "9999", "c": "0"}, dropped=("AAA",))  # fmt: skip
    assert deltas(f) == {("AAA", "a"): 3, ("AAA", "b"): 1, ("AAA", "c"): -4}
    assert market(f) == [] and f.dropped == ("AAA",)


def test_dropped_net_sell_keeps_only_the_cross() -> None:
    f = run([o("a", "AAA", 2), o("c", "AAA", -9)], {"a": "999", "c": "0"}, dropped=("AAA",))
    assert deltas(f) == {("AAA", "a"): 2, ("AAA", "c"): -2} and market(f) == []
    assert run([o("a", "AAA", 2)], {"a": "999"}, dropped=("AAA",)).plan.trader_orders == ()


def test_no_proceeds_sell() -> None:
    # 1 x 99 x 0.1 = 9.90 < commission 10: no market order, the internal cross stays
    opens = {**OPENS, "AAA": D(10)}
    f = run([o("c", "AAA", -1), o("c", "BBB", 1)], {"c": "111"}, opens=opens)
    assert f.no_proceeds == ("AAA",) and deltas(f) == {("BBB", "c"): 1}
    f = run([o("a", "AAA", 3), o("c", "AAA", -4)], {"a": "99", "c": "0"}, opens=opens)
    assert f.no_proceeds == ("AAA",) and deltas(f) == {("AAA", "a"): 3, ("AAA", "c"): -3}


def test_blocked_and_deferred() -> None:
    orders = [o("a", "AAA", 5), o("c", "AAA", -2), o("a", "BBB", -3), o("a", "EEE", 1)]
    f = run(orders, {"a": "600", "c": "0"}, blocked=("AAA",), no_bar=("BBB",))
    assert deltas(f) == {("EEE", "a"): 1} and f.reductions == ()
    assert f.deferred == (o("a", "BBB", -3),)
    # blocked or dropped symbols without a bar are not carried
    f = run(orders, {"a": "600"}, blocked=("AAA",), dropped=("BBB",), no_bar=("AAA", "BBB"))
    assert f.deferred == () and f.dropped == ("BBB",)


def test_circular_funding_collapses_to_nothing() -> None:
    # Documented consequence of the design, reported with T3.6b: two fully invested traders
    # swapping holdings could cross at the open for free, but as-if-market pricing makes each
    # buy smaller than the sale that pays it, so the loop shrinks both legs to zero.
    f = run([o("a", "AAA", -100), o("a", "BBB", 100), o("b", "AAA", 100), o("b", "BBB", -100)],
            {"a": "0", "b": "0"})  # fmt: skip
    assert f.plan.trader_orders == () and len(f.reductions) == 4


def test_foreign_sale_with_negative_sek_proceeds() -> None:
    # 1 x 1 EUR, no commission: 0.99 EUR -> 9.90 SEK - 20.00 fee = -10.10 SEK with no cash.
    cfg = CFG.model_copy(
        update={"commission": {"XETR": CommissionRule(currency="EUR", rate=D(0), minimum=D(0))}}
    )
    f = run([o("a", "EEE", -1)], {"a": "0"}, opens={"EEE": D(1)}, cfg=cfg)
    assert f.plan.net_orders == () and f.no_proceeds == ("EEE",)


def shipped(
    orders: list[TraderOrder], cash: dict[str, str], open_: str, cfg: CostConfig
) -> Funding:
    net = {n.symbol: n.quantity for n in net_orders(orders).net_orders}
    return fund(
        orders, approved=net, dropped=(), blocked=(), no_bar=(), opens={"EEE": D(open_)},
        fx={"EEE": D(11)}, instruments=INSTRUMENTS, cost_config=cfg,
        cash_sek={t: D(v) for t, v in cash.items()},
    )  # fmt: skip


def test_one_seller_part_without_sek_proceeds() -> None:
    # config/costs.yaml, 4 x 0.46 EUR: N 1.84, K 0.02, S 20.02, F 20.00, net +0.02 in total, but
    # c with 1 of 4: N 0.46, K 0.01 (tie to c), S 0.45/1.82 x 20.02 = 4.95, F 5.00 -> -0.05.
    cfg = load_cost_config(Path(__file__).resolve().parents[2] / "config" / "costs.yaml")
    f = shipped([o("c", "EEE", -1), o("d", "EEE", -3)], {"c": "0", "d": "0"}, "0.46", cfg)
    assert f.plan.trader_orders == () and f.no_proceeds == ("EEE",)
    # the same market parts next to a cross: the cross stays (split over the planned sells)
    f = shipped([o("a", "EEE", 1), o("c", "EEE", -1), o("d", "EEE", -4)],
                {"a": "30", "c": "0", "d": "0"}, "0.46", cfg)  # fmt: skip
    assert deltas(f) == {("EEE", "a"): 1, ("EEE", "d"): -1} and market(f) == []
    assert f.no_proceeds == ("EEE",)
    # equal sellers get 10.01 - 10.00 each: sold
    f = shipped([o("c", "EEE", -2), o("d", "EEE", -2)], {"c": "0", "d": "0"}, "0.46", cfg)
    assert market(f) == [("EEE", "SELL", 4)] and f.no_proceeds == ()


def test_one_seller_part_without_amount() -> None:
    # no costs, 3 x 0.002 EUR: N 0.01 goes to one of two sellers, the split has no cent for c
    cfg = CFG.model_copy(
        update={
            "commission": {"XETR": CommissionRule(currency="EUR", rate=D(0), minimum=D(0))},
            "fx": FxFeeConfig(rate=D(0), minimum_sek=D(0)),
        }
    )
    f = shipped([o("c", "EEE", -1), o("d", "EEE", -2)], {"c": "0", "d": "0"}, "0.002", cfg)
    assert f.plan.trader_orders == () and f.no_proceeds == ("EEE",)


def test_unpayable_sale_is_resolved_from_the_planned_buys() -> None:
    cfg = load_cost_config(Path(__file__).resolve().parents[2] / "config" / "costs.yaml")
    orders = [o("c", "EEE", -1), o("d", "EEE", -3), o("d", "AAA", 1)]
    f = fund(
        orders, approved={"EEE": D(4), "AAA": D(1)}, dropped=(), blocked=(), no_bar=(),
        opens={"EEE": D("0.46"), "AAA": D(100)}, fx={"EEE": D(11), "AAA": D(1)},
        instruments=INSTRUMENTS, cost_config=cfg, cash_sek={"c": D(0), "d": D("101.10")},
    )  # fmt: skip
    # 100.10 + min(10.00, 1 %) = 101.10 exactly, with no reserve on AAA. The reserve of the
    # unpayable EEE leg blocked the buy in the first solve; the re-solve starts from 1 again.
    assert deltas(f) == {("AAA", "d"): 1} and f.no_proceeds == ("EEE",)


def test_bad_inputs() -> None:
    orders = [o("a", "AAA", 5)]
    kw = dict(no_bar=(), opens=OPENS, fx=FX, instruments=INSTRUMENTS, cost_config=CFG)

    def call(**over: object) -> Funding:
        base: dict[str, object] = dict(
            approved={"AAA": D(5)}, dropped=(), blocked=(), cash_sek={"a": D(1)}, **kw
        )
        return fund(orders, **{**base, **over})  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="exactly one risk outcome"):
        call(approved={})
    with pytest.raises(ValueError, match="exactly one risk outcome"):
        call(dropped=("AAA",))
    with pytest.raises(ValueError, match="exactly one risk outcome"):
        call(approved={"AAA": D(5), "BBB": D(1)})
    with pytest.raises(ValueError, match="BBB: need exactly one risk outcome"):
        call(blocked=("BBB",))  # blocked without trader orders
    with pytest.raises(ValueError, match="not a whole number"):
        call(approved={"AAA": D("5.5")})
    with pytest.raises(ValueError, match="finite"):
        call(approved={"AAA": D("NaN")})
    with pytest.raises(ValueError, match="approved 4"):
        call(approved={"AAA": D(4)})
    with pytest.raises(ValueError, match="no open"):
        call(opens={})
    with pytest.raises(ValueError, match="no cash"):
        call(cash_sek={})
    with pytest.raises(ValueError, match="cash_sek of a"):
        call(cash_sek={"a": D(-1)})


def test_fully_crossed_blocked_symbol() -> None:
    f = run([o("a", "AAA", 5), o("c", "AAA", -5)], {"a": "0", "c": "0"}, blocked=("AAA",))
    assert f.plan.trader_orders == () and f.reductions == () and f.deferred == ()


def test_resolve_loop_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tradingbot.coordinator.funding._unpayable", lambda *_: True)
    with pytest.raises(RuntimeError, match="did not settle"):
        run([o("c", "AAA", -5)], {"c": "0"})


def test_invariant_errors() -> None:
    planned = [o("a", "AAA", 5), o("c", "AAA", -3)]
    ok = {"AAA": D(2)}
    check_funded(planned, planned, ok)
    with pytest.raises(RuntimeError, match="buy grew"):
        check_funded(planned, [o("a", "AAA", 6)], ok)
    with pytest.raises(RuntimeError, match="sale beyond planned"):
        check_funded(planned, [o("c", "AAA", -4)], ok)
    with pytest.raises(RuntimeError, match="not planned"):
        check_funded(planned, [o("b", "AAA", 1)], ok)
    with pytest.raises(RuntimeError, match="not planned"):
        check_funded(planned, [o("a", "AAA", -1)], ok)
    with pytest.raises(RuntimeError, match="flipped the market order to SELL"):
        check_funded(planned, [o("c", "AAA", -1)], ok)
    with pytest.raises(RuntimeError, match="exceeds approved 2"):
        check_funded(planned, [o("a", "AAA", 5), o("c", "AAA", -2)], ok)
