import random
from decimal import Decimal as D

import pytest

from tradingbot.coordinator import TraderOrder, hold_back, net_orders
from tradingbot.domain.side import Side


def o(tid: str, symbol: str, delta: int) -> TraderOrder:
    return TraderOrder(tid, symbol, D(delta))


def test_sellers_share_crossed_plus_clipped() -> None:
    orders = [o("a", "AAA", -150), o("b", "AAA", -75), o("c", "AAA", 20), o("a", "BBB", 5)]
    today, held = hold_back(net_orders(orders), {"AAA": D(75)})
    # 95 of 225: a 63.33, b 31.67 -> 63 + 32.
    assert today == (o("a", "AAA", -63), o("b", "AAA", -32), o("c", "AAA", 20), o("a", "BBB", 5))
    assert held == (o("a", "AAA", -87), o("b", "AAA", -43))


def test_ties_go_to_the_first_id_and_zero_parts_are_left_out() -> None:
    plan = net_orders([o("a", "AAA", -1), o("b", "AAA", -1), o("c", "AAA", -1)])
    assert hold_back(plan, {"AAA": D(1)}) == (
        (o("a", "AAA", -1),),
        (o("b", "AAA", -1), o("c", "AAA", -1)),
    )
    assert hold_back(plan, {}) == hold_back(plan, {"AAA": D(3)}) == (plan.trader_orders, ())


def test_random_splits_net_to_the_clipped_quantity() -> None:
    r = random.Random(1)
    clipped_runs = 0
    for _ in range(300):
        deltas = {f"t{i}": r.randint(-50, 20) for i in range(r.randint(1, 5))}
        plan = net_orders([o(t, "AAA", d) for t, d in deltas.items() if d])
        if not plan.net_orders or plan.net_orders[0].side is Side.BUY:
            continue
        clipped_runs += 1
        clip = D(r.randint(1, int(plan.net_orders[0].quantity)))
        today, held = hold_back(plan, {"AAA": clip})
        (net,) = net_orders(today).net_orders
        assert (net.side, net.quantity) == (Side.SELL, clip)
        sums = {t: D(0) for t in deltas}
        for x in (*today, *held):
            assert x.delta * deltas[x.trader_id] > 0
            sums[x.trader_id] += x.delta
        assert sums == deltas and all(x.delta < 0 for x in held)
    assert clipped_runs > 100


@pytest.mark.parametrize(
    ("symbol", "quantity", "match"),
    [
        ("AAA", "0", "cannot clip"),
        ("AAA", "6", "cannot clip"),
        ("AAA", "1.5", "cannot clip"),
        ("BBB", "1", "only a net sell"),
        ("ZZZ", "1", "only a net sell"),
    ],
)
def test_bad_clips_raise(symbol: str, quantity: str, match: str) -> None:
    plan = net_orders([o("a", "AAA", -5), o("a", "BBB", 5)])
    with pytest.raises(ValueError, match=match):
        hold_back(plan, {symbol: D(quantity)})
