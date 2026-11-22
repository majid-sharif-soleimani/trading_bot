from decimal import Decimal as D

import pytest

from tradingbot.backtest.costs import Side
from tradingbot.coordinator import Execution, Plan, TraderFill, TraderInput, attribute, plan_orders
from tradingbot.strategies.base import TargetPortfolio

PRICES = {"AAA": D("100"), "EEE": D("50")}
FX = {"AAA": D(1), "EEE": D("11")}


def t(
    tid: str, budget: str, weights: dict[str, str], holdings: dict[str, str] | None = None
) -> TraderInput:
    return TraderInput(
        tid,
        D(budget),
        TargetPortfolio({k: D(v) for k, v in weights.items()}),
        {k: D(v) for k, v in (holdings or {}).items()},
    )


def buyers_vs_seller(n_buyers: int = 2, seller_holds: str = "0") -> Plan:
    """AAA: n buyers each +10 (budget 1000), optionally one seller."""
    ts = [t(f"b{i}", "1000", {"AAA": "1"}) for i in range(n_buyers)]
    if D(seller_holds):
        ts.append(t("s", "0", {}, {"AAA": seller_holds}))
    return plan_orders(ts, PRICES, FX)


def ex(
    e: str = "0", price: str = "100", fill: str | None = None, comm: str = "0", fee: str = "0"
) -> Execution:
    return Execution(D(price), D(e), D(fill) if fill else None, D(comm), D(fee))


def by_trader(fills: list[TraderFill]) -> dict[str, TraderFill]:
    return {f.trader_id: f for f in fills}


def test_full_execution_no_crossing() -> None:
    plan = buyers_vs_seller()
    fills = attribute(plan, {"AAA": ex("20", fill="101", comm="2", fee="1")})
    assert [(f.trader_id, f.market_quantity, f.internal_quantity) for f in fills] == [
        ("b0", D(10), D(0)),
        ("b1", D(10), D(0)),
    ]
    assert sum(f.commission for f in fills) == D(2)
    assert all(f.fill_price == D(101) for f in fills)


def test_partial_pro_rata_with_tie_break_by_id() -> None:
    plan = buyers_vs_seller()  # deltas 10, 10; E=5 -> 2.5 each, remainder to b0
    fills = by_trader(attribute(plan, {"AAA": ex("5", fill="100")}))
    assert fills["b0"].market_quantity == D(3) and fills["b1"].market_quantity == D(2)


def test_zero_execution() -> None:
    plan = buyers_vs_seller()
    assert attribute(plan, {"AAA": ex("0")}) == []


def test_zero_execution_keeps_internal_cross() -> None:
    plan = buyers_vs_seller(1, "4")
    fills = by_trader(attribute(plan, {"AAA": ex("0", price="99")}))
    assert fills["b0"].internal_quantity == D(4) and fills["b0"].market_quantity == D(0)
    assert fills["b0"].fill_price is None and fills["b0"].reference_price == D(99)
    assert fills["s"].side is Side.SELL and fills["s"].internal_quantity == D(4)


def test_cost_cents_split_with_remainder() -> None:
    plan = buyers_vs_seller(3)
    fills = attribute(plan, {"AAA": ex("30", fill="100", comm="10.01", fee="0.02")})
    assert [f.commission for f in fills] == [D("3.34"), D("3.34"), D("3.33")]
    assert sum(f.commission for f in fills) == D("10.01")
    assert sum(f.fx_fee_sek for f in fills) == D("0.02")


def test_fully_netted_symbol() -> None:
    plan = plan_orders([t("a", "500", {"AAA": "1"}), t("b", "0", {}, {"AAA": "5"})], PRICES, FX)
    fills = attribute(plan, {"AAA": ex("0", price="98")})
    assert {(f.trader_id, f.side, f.internal_quantity) for f in fills} == {
        ("a", Side.BUY, D(5)),
        ("b", Side.SELL, D(5)),
    }
    with pytest.raises(ValueError, match="executed"):
        attribute(plan, {"AAA": ex("1", fill="100")})


def test_errors() -> None:
    plan = buyers_vs_seller()
    with pytest.raises(ValueError, match="no execution"):
        attribute(plan, {})
    with pytest.raises(ValueError, match="executed"):
        attribute(plan, {"AAA": ex("21", fill="100")})
    with pytest.raises(ValueError, match="fill_price"):
        attribute(plan, {"AAA": ex("5")})
    with pytest.raises(ValueError, match="cents"):
        attribute(plan, {"AAA": ex("5", fill="100", comm="1.005")})


def test_golden_three_traders_two_symbols() -> None:
    # AAA: SEK, close 100.  EEE: EUR, close 50, fx 11 (550 SEK/share).
    # trader  budget  target       holds        AAA delta   EEE delta
    # a       10000   AAA .5,EEE .5  AAA 20     50-20 = +30  floor(5000/550)=9 -> +9
    # b       10000   EEE 1          AAA 25,EEE 20   -25     floor(10000/550)=18 -> -2
    # c        6000   AAA .5,EEE .5  -          30 -> +30    floor(3000/550)=5 -> +5
    # AAA: buys 60, sells 25 -> X=25, net BUY 35; market executes E=20 (comm 10.01, fee 3.00)
    #   large side gets 45: a 23, c 22 (22.5 each, tie -> a); internal 25 pro rata:
    #   a 13, c 12 (12.78/12.22 -> floor 12,12, remainder to larger fraction a)
    #   market a 10, c 10; commission 1001c -> 501/500; fee 300c -> 150/150
    # EEE: buys 14, sells 2 -> X=2, net BUY 12; E=12 (comm 6.00, fee 2.00)
    #   large side gets 14: a 9, c 5; internal 2 pro rata: a 1, c 1 (1.28/0.71 -> c gets remainder)
    #   market a 8, c 4; commission 600c -> 400/200; fee 200c -> 133/67
    plan = plan_orders(
        [
            t("a", "10000", {"AAA": "0.5", "EEE": "0.5"}, {"AAA": "20"}),
            t("b", "10000", {"EEE": "1"}, {"AAA": "25", "EEE": "20"}),
            t("c", "6000", {"AAA": "0.5", "EEE": "0.5"}),
        ],
        PRICES,
        FX,
    )
    assert plan.crossed == {"AAA": D(25), "EEE": D(2)}
    assert [(n.symbol, n.side, n.quantity) for n in plan.net_orders] == [
        ("AAA", Side.BUY, D(35)),
        ("EEE", Side.BUY, D(12)),
    ]
    fills = attribute(
        plan,
        {
            "AAA": ex("20", price="99", fill="100.5", comm="10.01", fee="3.00"),
            "EEE": ex("12", price="49", fill="49.5", comm="6.00", fee="2.00"),
        },
    )
    got = [
        (f.symbol, f.trader_id, f.side.value, int(f.internal_quantity), int(f.market_quantity),
         f.commission, f.fx_fee_sek)
        for f in fills
    ]  # fmt: skip
    assert got == [
        ("AAA", "a", "BUY", 13, 10, D("5.01"), D("1.50")),
        ("AAA", "b", "SELL", 25, 0, D(0), D(0)),
        ("AAA", "c", "BUY", 12, 10, D("5.00"), D("1.50")),
        ("EEE", "a", "BUY", 1, 8, D("4.00"), D("1.33")),
        ("EEE", "b", "SELL", 2, 0, D(0), D(0)),
        ("EEE", "c", "BUY", 1, 4, D("2.00"), D("0.67")),
    ]


def test_net_sell_with_crossing_and_partial_execution() -> None:
    plan = plan_orders(
        [t("a", "0", {}, {"AAA": "10"}), t("b", "600", {"AAA": "1"})], PRICES, FX
    )  # A sells 10, B buys 6: net SELL 4, crossed 6
    fills = by_trader(attribute(plan, {"AAA": ex("2", fill="100", comm="1", fee="0.50")}))
    assert (fills["a"].internal_quantity, fills["a"].market_quantity) == (D(6), D(2))
    assert fills["a"].side is Side.SELL and fills["a"].commission == D(1)
    assert (fills["b"].internal_quantity, fills["b"].market_quantity) == (D(6), D(0))
    assert fills["b"].commission == D(0) and fills["b"].fill_price is None


def test_small_side_with_several_traders() -> None:
    plan = plan_orders(
        [
            t("a", "0", {}, {"AAA": "10"}),
            t("b", "0", {}, {"AAA": "5"}),
            t("c", "2000", {"AAA": "1"}),
        ],
        PRICES,
        FX,
    )  # buys 20, sells 15
    fills = by_trader(attribute(plan, {"AAA": ex("0")}))
    assert (fills["a"].internal_quantity, fills["b"].internal_quantity) == (D(10), D(5))
    assert fills["c"].internal_quantity == D(15) and fills["c"].market_quantity == D(0)


def test_bad_execution_values() -> None:
    with pytest.raises(ValueError, match="reference_price"):
        ex("0", price="0")
    with pytest.raises(ValueError, match="fill_price"):
        ex("5", fill="0")
    with pytest.raises(ValueError, match="absent"):
        ex("0", fill="100")
    with pytest.raises(ValueError, match="absent"):
        ex("0", comm="1")
    with pytest.raises(ValueError, match="absent"):
        ex("0", fee="1")


def test_unknown_execution_symbol_raises() -> None:
    plan = buyers_vs_seller()
    with pytest.raises(ValueError, match="no trader orders"):
        attribute(plan, {"AAA": ex("0"), "EEE": ex("0")})
