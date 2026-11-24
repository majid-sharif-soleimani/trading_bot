from decimal import Decimal as D

import pytest

from tradingbot.coordinator import (
    NetOrder,
    Plan,
    Skipped,
    TraderInput,
    TraderOrder,
    net_orders,
    plan_orders,
)
from tradingbot.domain.side import Side
from tradingbot.strategies.base import TargetPortfolio


def trader(
    tid: str, budget: str, weights: dict[str, str], holdings: dict[str, str] | None = None
) -> TraderInput:
    return TraderInput(
        tid,
        D(budget),
        TargetPortfolio({k: D(v) for k, v in weights.items()}),
        {k: D(v) for k, v in (holdings or {}).items()},
    )


PRICES = {"AAA": D("100"), "EEE": D("50")}
FX = {"AAA": D(1), "EEE": D("11")}


def deltas(plan: Plan) -> dict[tuple[str, str], D]:
    return {(o.symbol, o.trader_id): o.delta for o in plan.trader_orders}


def test_sizing_sek_and_eur_floor() -> None:
    plan = plan_orders(
        [trader("a", "1050", {"AAA": "1"}), trader("b", "1200", {"EEE": "1"})], PRICES, FX
    )
    # SEK: 1050/100 = 10.5 -> 10; EUR: 1200/(50*11) = 2.18 -> 2
    assert deltas(plan) == {("AAA", "a"): D(10), ("EEE", "b"): D(2)}


def test_budget_zero_sells_everything_with_price() -> None:
    t = trader("a", "0", {"AAA": "1"}, {"AAA": "7", "ZZZ": "3"})
    plan = plan_orders([t], PRICES, FX)
    assert deltas(plan) == {("AAA", "a"): D(-7)}
    assert plan.skipped == (Skipped("a", "ZZZ"),)


def test_missing_price_keeps_holdings_and_reports_target() -> None:
    t = trader("a", "1000", {"ZZZ": "0.5"}, {"ZZZ": "4"})
    plan = plan_orders([t], PRICES, FX)
    assert plan.trader_orders == () and plan.skipped == (Skipped("a", "ZZZ"),)


def test_held_symbol_outside_target_is_sold() -> None:
    plan = plan_orders([trader("a", "1000", {}, {"AAA": "5"})], PRICES, FX)
    assert deltas(plan) == {("AAA", "a"): D(-5)}


def test_validation() -> None:
    with pytest.raises(ValueError, match="whole number"):
        trader("a", "1", {}, {"AAA": "1.5"})
    with pytest.raises(ValueError, match="unique"):
        plan_orders([trader("a", "1", {}), trader("a", "1", {})], PRICES, FX)
    with pytest.raises(ValueError, match=">= 0"):
        trader("a", "-1", {})
    with pytest.raises(ValueError, match="FX"):
        plan_orders([trader("a", "1000", {"AAA": "1"})], PRICES, {})
    with pytest.raises(ValueError, match="> 0"):
        plan_orders([], {"AAA": D(0)}, FX)


def test_netting_sell_vs_buy() -> None:
    plan = plan_orders(
        [trader("a", "0", {}, {"AAA": "10"}), trader("b", "600", {"AAA": "1"})], PRICES, FX
    )
    assert plan.net_orders == (NetOrder("AAA", Side.SELL, D(4)),)
    assert plan.crossed["AAA"] == D(6)


def test_netting_cancels_exactly() -> None:
    plan = plan_orders(
        [trader("a", "500", {"AAA": "1"}), trader("b", "0", {}, {"AAA": "5"})], PRICES, FX
    )
    assert plan.net_orders == () and plan.crossed["AAA"] == D(5)
    assert len(plan.trader_orders) == 2


def test_same_side_no_crossing_and_symbols_independent() -> None:
    plan = plan_orders(
        [
            trader("a", "500", {"AAA": "1"}),
            trader("b", "500", {"AAA": "1"}),
            trader("c", "0", {}, {"EEE": "2"}),
        ],
        PRICES,
        FX,
    )
    assert plan.crossed == {"AAA": D(0), "EEE": D(0)}
    assert plan.net_orders == (
        NetOrder("EEE", Side.SELL, D(2)),
        NetOrder("AAA", Side.BUY, D(10)),
    )


def test_plan_independent_of_input_order() -> None:
    ts = [
        trader("b", "600", {"AAA": "1"}),
        trader("a", "0", {}, {"AAA": "10", "EEE": "1"}),
        trader("c", "1200", {"EEE": "1"}),
    ]
    p1 = plan_orders(ts, PRICES, FX)
    p2 = plan_orders(ts[::-1], PRICES, FX)
    assert p1 == p2
    assert [(o.symbol, o.trader_id) for o in p1.trader_orders] == sorted(
        (o.symbol, o.trader_id) for o in p1.trader_orders
    )


def test_fx_validated_for_every_priced_symbol() -> None:
    with pytest.raises(ValueError, match="FX"):
        plan_orders([], PRICES, {"AAA": D(1)})


def test_net_orders_nets_sorts_and_keeps_skipped() -> None:
    os = [
        TraderOrder("b", "AAA", D(10)),
        TraderOrder("c", "EEE", D(-2)),
        TraderOrder("a", "AAA", D(-4)),
    ]
    plan = net_orders(os, [Skipped("a", "ZZZ")])
    assert plan.trader_orders == (os[2], os[0], os[1])
    assert plan.net_orders == (NetOrder("EEE", Side.SELL, D(2)), NetOrder("AAA", Side.BUY, D(6)))
    assert plan.crossed == {"AAA": D(4), "EEE": D(0)}
    assert plan.skipped == (Skipped("a", "ZZZ"),)
    assert net_orders([]) == Plan((), (), {}, ())


def test_net_orders_rejects_duplicates() -> None:
    ok = [TraderOrder("a", "AAA", D(1)), TraderOrder("a", "EEE", D(1))]
    assert len(net_orders(ok).net_orders) == 2
    with pytest.raises(ValueError, match="duplicate order of a in AAA"):
        net_orders([*ok, TraderOrder("a", "AAA", D(-1))])


@pytest.mark.parametrize("delta", [D(0), D("1.5"), D("NaN"), D("Infinity"), 1])
def test_net_orders_rejects_bad_delta(delta: D) -> None:
    with pytest.raises(ValueError, match="delta of a in AAA"):
        net_orders([TraderOrder("a", "AAA", delta)])


def test_plan_orders_uses_net_orders() -> None:
    ts = [trader("a", "0", {}, {"AAA": "10", "ZZZ": "1"}), trader("b", "600", {"AAA": "1"})]
    plan = plan_orders(ts, PRICES, FX)
    assert net_orders(plan.trader_orders[::-1], plan.skipped) == plan
