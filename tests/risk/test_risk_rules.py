from dataclasses import replace
from decimal import Decimal as D
from types import MappingProxyType

import pytest

from tradingbot.backtest.costs import CostConfig
from tradingbot.coordinator import NetOrder, Plan, TraderOrder
from tradingbot.domain.side import Side
from tradingbot.risk import (
    OrderCheck,
    RiskAction,
    RiskConfig,
    RiskDecision,
    RiskRule,
    SystemStatus,
    TargetCheck,
    TraderRiskInput,
    check_orders,
    check_targets,
)

CFG = RiskConfig(
    trader_max_drawdown=D("0.25"),
    system_max_drawdown=D("0.20"),
    max_symbol_weight=D(1),
    max_symbol_capital_share=D(1),
    symbol_weight_caps={"CAP": D("0.25"), "INVE-B": D("0.25")},
    max_cost_share=D("0.005"),
)
COSTS = CostConfig.model_validate(
    {
        "commission": {
            "XSTO": {"currency": "SEK", "rate": "0", "minimum": "10"},
            "XETR": {"currency": "EUR", "rate": "0", "minimum": "1"},
        },
        "slippage": {"default_bps": "0"},
        "fx": {"rate": "0", "minimum_sek": "20"},
    }
)
INSTR = {"AAA": ("XSTO", "SEK"), "EEE": ("XETR", "EUR")}
FX = {"AAA": D(1), "EEE": D(11)}


def status(**over: object) -> SystemStatus:
    base: dict[str, object] = dict(
        kill_switch=False,
        reconciliation_ok=True,
        data_complete=True,
        broker_connected=True,
        nav=D(100),
        nav_peak=D(100),
    )
    return SystemStatus(**{**base, **over})  # type: ignore[arg-type]


def trader(
    tid: str, weights: dict[str, object], nav: str = "100", disabled: bool = False
) -> TraderRiskInput:
    return TraderRiskInput(tid, weights, D(nav), D(100), D(1000), disabled)  # type: ignore[arg-type]


def targets(st: SystemStatus, ts: list[TraderRiskInput], cfg: RiskConfig = CFG) -> TargetCheck:
    """Nothing held and ample capital, so the capital cap never binds."""
    return check_targets(st, ts, cfg, held_sek={t.trader_id: {} for t in ts}, capital_sek=D(10**6))


def plan(orders: list[tuple[str, str, int]], nets: list[tuple[str, Side, int]]) -> Plan:
    return Plan(
        tuple(TraderOrder(t, s, D(q)) for t, s, q in orders),
        tuple(NetOrder(s, side, D(q)) for s, side, q in nets),
        MappingProxyType({}),
        (),
    )


def orders(
    p: Plan,
    price: str = "100",
    *,
    st: SystemStatus | None = None,
    holdings: dict[str, dict[str, D]] | None = None,
    capital: str = "1000000",
    sent: frozenset[str] = frozenset(),
    cfg: RiskConfig = CFG,
) -> OrderCheck:
    prices = {"AAA": D(price), "EEE": D(price)}
    return check_orders(
        st or status(), p, holdings or {}, prices, FX, INSTR, D(capital), "run1", sent, COSTS, cfg
    )


def well_formed(decisions: tuple[RiskDecision, ...]) -> None:
    for d in decisions:
        assert isinstance(d.rule, RiskRule) and isinstance(d.action, RiskAction)
        assert d.reason and any(c.isdigit() for c in d.reason + "".join(d.details.values()))
        assert all(isinstance(v, str) for v in d.details.values())


BUY_AAA = plan([("a", "AAA", 20)], [("AAA", Side.BUY, 20)])


def test_rule1_kill_switch_halts_both_stages() -> None:
    st = status(kill_switch=True)
    tc = targets(st, [trader("a", {"AAA": D(1)})])
    assert tc.halted and not tc.targets
    assert [d.rule for d in tc.decisions] == [RiskRule.KILL_SWITCH]
    # Calling check_orders directly cannot bypass it.
    oc = orders(BUY_AAA, st=st)
    assert oc.halted and oc.approved == oc.dropped == oc.already_sent == ()
    assert oc.blocked_symbols == frozenset()
    assert [(d.rule, d.action) for d in oc.decisions] == [(RiskRule.KILL_SWITCH, RiskAction.HALTED)]


@pytest.mark.parametrize("flag", ["reconciliation_ok", "data_complete", "broker_connected"])
def test_rule2_single_failed_health_flag_halts(flag: str) -> None:
    st = status(**{flag: False})
    for result in (targets(st, []), orders(BUY_AAA, st=st)):
        assert result.halted
        assert [(d.rule, d.details["flag"]) for d in result.decisions] == [
            (RiskRule.SYSTEM_HEALTH, flag)
        ]
    assert orders(BUY_AAA, st=st).approved == ()


def test_rule3_trader_drawdown_at_limit_passes_past_limit_disables() -> None:
    tc = targets(
        status(),
        [
            trader("at", {"AAA": D("0.5")}, nav="75"),
            trader("past", {"AAA": D("0.5")}, nav="74.99"),
            trader("off", {"AAA": D(1), "": D(-1)}, disabled=True),  # full target, bad weights
        ],
    )
    assert dict(tc.targets["at"].weights) == {"AAA": D("0.5")}
    assert dict(tc.targets["past"].weights) == {}
    assert dict(tc.targets["off"].weights) == {}
    assert tc.newly_disabled == frozenset({"past"})
    assert [(d.rule, d.action, d.trader_id) for d in tc.decisions] == [
        (RiskRule.TRADER_DRAWDOWN, RiskAction.DISABLED, "past"),
        (RiskRule.TRADER_DRAWDOWN, RiskAction.DISABLED, "off"),
    ]
    assert tc.decisions[0].details == {"drawdown": "0.2501", "max_drawdown": "0.25"}
    well_formed(tc.decisions)


def test_rule3_reported_even_when_halted() -> None:
    st = status(kill_switch=True)
    tc = targets(st, [trader("past", {"AAA": D(1)}, nav="70"), trader("ok", {})])
    assert tc.halted and not tc.targets and tc.newly_disabled == frozenset({"past"})
    assert [(d.rule, d.trader_id) for d in tc.decisions] == [
        (RiskRule.KILL_SWITCH, None),
        (RiskRule.TRADER_DRAWDOWN, "past"),
    ]


TRIP = [
    (RiskRule.SYSTEM_DRAWDOWN, RiskAction.HALTED),
    (RiskRule.SYSTEM_DRAWDOWN, RiskAction.ALERT),
]
BREACH = status(nav=D("79.99"))
LATCHED = status(nav=D(99), system_tripped=True)  # drawdown recovered
SELL_20 = plan([("a", "AAA", -20)], [("AAA", Side.SELL, 20)])
HOLD_20 = {"a": {"AAA": D(20)}}


def kinds(decisions: tuple[RiskDecision, ...]) -> list[tuple[RiskRule, RiskAction]]:
    return [(d.rule, d.action) for d in decisions]


def test_rule4_at_limit_passes() -> None:
    tc = targets(status(nav=D(80)), [trader("a", {"AAA": D(1)})])
    assert not tc.halted and not tc.liquidate and tc.targets["a"].weights and tc.decisions == ()


@pytest.mark.parametrize(
    ("st", "latched", "why"),
    [
        (BREACH, "false", "system drawdown 0.2001 past limit 0.2"),
        (LATCHED, "true", "system halt latched, drawdown 0.01, limit 0.2"),
        (status(nav=D(70), system_tripped=True), "true", "latched, drawdown 0.3, limit 0.2"),
    ],
)
def test_rule4_active_liquidates_every_trader(st: SystemStatus, latched: str, why: str) -> None:
    ts = [
        trader("a", {"AAA": D(1)}),
        trader("bad", {"AAA": D(-1)}),  # rule 6 would keep its holdings
        trader("cap", {"CAP": D(1)}),  # rule 5 would trim
        trader("off", {}, disabled=True),
        trader("past", {"AAA": D(1)}, nav="70"),
    ]
    tc = targets(st, ts)
    assert tc.liquidate and not tc.halted
    assert {t: dict(p.weights) for t, p in tc.targets.items()} == {t.trader_id: {} for t in ts}
    assert tc.newly_disabled == {"past"}
    disabled = (RiskRule.TRADER_DRAWDOWN, RiskAction.DISABLED)
    assert kinds(tc.decisions) == [*TRIP, disabled, disabled]
    assert why in tc.decisions[0].reason
    assert set(tc.decisions[0].details) == {
        "drawdown",
        "max_drawdown",
        "nav",
        "nav_peak",
        "latched",
    }
    assert tc.decisions[0].details["latched"] == latched
    well_formed(tc.decisions)


@pytest.mark.parametrize("st", [BREACH, LATCHED])
def test_rule4_holder_missing_from_traders_raises(st: SystemStatus) -> None:
    ts = [trader("a", {})]

    def run(held: dict[str, dict[str, D]], s: SystemStatus = st) -> TargetCheck:
        return check_targets(s, ts, CFG, held_sek=held, capital_sek=D(1))

    for value in (D(5), D("NaN"), D("sNaN"), D(-5)):
        with pytest.raises(ValueError, match=r"liquidation needs every holder.*\['x'\]"):
            run({"a": {}, "x": {"AAA": value}})
    assert run({"a": {}, "x": {}, "y": {"AAA": D(0)}}).liquidate  # they hold nothing
    with pytest.raises(ValueError, match="held_sek has no entry for trader a"):
        run({"x": {}})
    killed = run({"x": {"AAA": D(5)}}, status(nav=D(70), kill_switch=True))
    assert killed.halted  # rule 1 is never masked


def test_rule4_bad_sek_inputs_do_not_mask_the_liquidation() -> None:
    t = TraderRiskInput("a", {}, D(100), D(100), D("NaN"))
    held = {"a": {"AAA": D("NaN")}}  # presence only
    assert check_targets(BREACH, [t], CFG, held_sek=held, capital_sek=D("NaN")).liquidate


@pytest.mark.parametrize(
    ("over", "trip"),
    [
        ({}, False),
        ({"nav": D(80)}, False),  # at the limit
        ({"kill_switch": True}, False),
        ({"nav": D(70)}, True),
        ({"system_tripped": True, "nav": D(70)}, True),
        ({"system_tripped": True}, True),  # recovered drawdown
        ({"kill_switch": True, "nav": D(70)}, True),  # rule 1 does not affect it
        ({"kill_switch": True, "system_tripped": True}, True),
        ({"reconciliation_ok": False, "nav": D(70)}, False),
        ({"data_complete": False, "nav": D(70)}, False),
        ({"broker_connected": False, "nav": D(70)}, False),
        ({"data_complete": False, "system_tripped": True}, False),
        ({"kill_switch": True, "data_complete": False, "nav": D(70)}, False),
    ],
)
def test_system_trip_tells_the_caller_to_latch(over: dict[str, object], trip: bool) -> None:
    assert targets(status(**over), [trader("a", {})]).system_trip is trip


def test_target_check_never_halted_and_liquidating() -> None:
    with pytest.raises(ValueError, match="halted and liquidate"):
        TargetCheck(True, True, True, {}, frozenset(), ())


def test_rule4_halted_row_can_accompany_approved_sells() -> None:
    oc = orders(SELL_20, st=BREACH, holdings=HOLD_20)
    assert not oc.halted and len(oc.approved) == 1
    assert TRIP[0] in kinds(oc.decisions)


@pytest.mark.parametrize(
    "flag",
    [
        {"kill_switch": True},
        {"reconciliation_ok": False},
        {"data_complete": False},
        {"broker_connected": False},
    ],
)
@pytest.mark.parametrize("trip", [{"nav": D(70)}, {"system_tripped": True}])
def test_rules_1_and_2_override_rule4_with_trip_reported(
    flag: dict[str, object], trip: dict[str, object]
) -> None:
    st = status(**flag, **trip)
    tc = targets(st, [trader("a", {"AAA": D(1)}), trader("past", {}, nav="70")])
    assert tc.halted and not tc.liquidate and not tc.targets
    assert tc.newly_disabled == {"past"}
    assert kinds(tc.decisions)[1:3] == TRIP
    oc = orders(SELL_20, st=st, holdings=HOLD_20)  # not even a sell to cash
    assert oc.halted and oc.approved == oc.dropped == oc.already_sent == ()
    assert kinds(oc.decisions)[1:] == TRIP


@pytest.mark.parametrize("st", [BREACH, LATCHED])
@pytest.mark.parametrize(
    ("p", "who", "details"),
    [
        (BUY_AAA, "a", {"delta": "20"}),
        # Hidden by netting: net sell, fully crossed, or next to a genuine sell.
        (
            plan([("a", "AAA", -20), ("b", "AAA", 1)], [("AAA", Side.SELL, 19)]),
            "b",
            {"delta": "1"},
        ),
        (plan([("a", "AAA", -5), ("b", "AAA", 5)], []), "b", {"delta": "5"}),
        (
            plan([("a", "AAA", -20), ("b", "EEE", 3)], [("AAA", Side.SELL, 20)]),
            "b",
            {"delta": "3"},
        ),
        # A hand-built plan whose market buy has no trader order.
        (plan([], [("AAA", Side.BUY, 5)]), None, {"net_quantity": "5"}),
        (plan([("a", "AAA", -5)], [("AAA", Side.BUY, 5)]), None, {"net_quantity": "5"}),
    ],
)
def test_rule4_any_buy_halts_everything(
    st: SystemStatus, p: Plan, who: str | None, details: dict[str, str]
) -> None:
    # No prices at all: missing market data never masks the halt.
    oc = check_orders(st, p, HOLD_20, {}, {}, {}, D(10**6), "r", ("r:AAA:BUY",), COSTS, CFG)
    assert oc.halted and oc.approved == oc.dropped == oc.already_sent == ()
    assert oc.blocked_symbols == frozenset()
    rejected = (RiskRule.SYSTEM_DRAWDOWN, RiskAction.REJECTED)
    assert kinds(oc.decisions)[:3] == [*TRIP, rejected]
    buys = [d for d in oc.decisions if d.action is RiskAction.REJECTED]
    assert (who, details) in [(d.trader_id, dict(d.details)) for d in buys]
    well_formed(oc.decisions)


@pytest.mark.parametrize("st", [BREACH, LATCHED])
def test_rule4_sells_pass_rules_6_9_8_7_unchanged(st: SystemStatus) -> None:
    def run(price: str = "100", **kw: object) -> OrderCheck:
        kw.setdefault("holdings", HOLD_20)
        free = orders(SELL_20, price, **kw)  # type: ignore[arg-type]
        oc = orders(SELL_20, price, st=st, **kw)  # type: ignore[arg-type]
        assert not oc.halted and kinds(oc.decisions)[:2] == TRIP
        assert oc.decisions[2:] == free.decisions
        assert (oc.approved, oc.dropped) == (free.approved, free.dropped)
        assert (oc.already_sent, oc.blocked_symbols) == (free.already_sent, free.blocked_symbols)
        return oc

    assert [a.net_order for a in run().approved] == list(SELL_20.net_orders)
    assert run(holdings={"a": {"AAA": D(19)}}).blocked_symbols == {"AAA"}  # rule 6
    assert [a.key for a in run(sent=frozenset({"run1:AAA:SELL"})).already_sent] == [
        "run1:AAA:SELL"
    ]  # rule 9
    clipped = run(capital="3000")  # rule 8: no bypass, 15 of 20 shares
    assert [x.net_order.quantity for x in clipped.approved] == [15]
    assert kinds(clipped.decisions)[2:] == [
        (RiskRule.ORDER_SIZE, RiskAction.TRIMMED),
        (RiskRule.ORDER_SIZE, RiskAction.ALERT),
    ]
    assert kinds(run("0.4").decisions)[2:] == [  # rule 7: no proceeds
        (RiskRule.COST_FILTER, RiskAction.DROPPED),
        (RiskRule.COST_FILTER, RiskAction.ALERT),
    ]


BAD_DELTAS = [D("NaN"), D("sNaN"), D("Infinity"), D("-Infinity"), -5, -5.0, 5.0]


@pytest.mark.parametrize("st", [status(), BREACH])
@pytest.mark.parametrize("delta", BAD_DELTAS)
def test_malformed_trader_delta_raises_but_never_masks_a_halt(
    st: SystemStatus, delta: object
) -> None:
    bad = TraderOrder("b", "AAA", delta)  # type: ignore[arg-type]
    sells = replace(SELL_20, trader_orders=(*SELL_20.trader_orders, bad))
    with pytest.raises(ValueError, match="delta of b in AAA must be a finite Decimal"):
        orders(sells, st=st, holdings=HOLD_20)
    assert orders(sells, st=status(kill_switch=True)).halted
    buy = replace(sells, trader_orders=(*sells.trader_orders, TraderOrder("c", "EEE", D(1))))
    assert orders(buy, st=BREACH).halted


def test_duplicate_net_order_symbol_raises_but_never_masks_a_halt() -> None:
    p = plan([("a", "AAA", -20)], [("AAA", Side.SELL, 20), ("AAA", Side.SELL, 20)])
    for st in (status(), BREACH):
        with pytest.raises(ValueError, match="duplicate net order for AAA"):
            orders(p, st=st, holdings={"a": {"AAA": D(40)}})
    assert orders(p, st=status(data_complete=False)).halted
    bought = replace(p, net_orders=(*p.net_orders, NetOrder("AAA", Side.BUY, D("sNaN"))))
    assert orders(bought, st=BREACH).halted


def test_rule4_sells_still_need_valid_inputs() -> None:
    with pytest.raises(ValueError, match="AAA: missing price"):
        check_orders(BREACH, SELL_20, HOLD_20, {}, FX, INSTR, D(1), "r", (), COSTS, CFG)


@pytest.mark.parametrize("value", [None, 0, "", "false"])
def test_system_tripped_must_be_a_bool(value: object) -> None:
    assert not status().system_tripped
    with pytest.raises(ValueError, match="system_tripped"):
        status(system_tripped=value)  # an unset latch must never read as "not tripped"


def test_rule5_trims_to_override_and_default_cap() -> None:
    cfg = CFG.model_copy(update={"max_symbol_weight": D("0.5")})
    tc = targets(
        status(), [trader("a", {"CAP": D("0.3"), "AAA": D("0.6"), "BBB": D("0.1"), "Z": D(0)})], cfg
    )
    assert dict(tc.targets["a"].weights) == {"CAP": D("0.25"), "AAA": D("0.5"), "BBB": D("0.1")}
    assert [(d.rule, d.action, d.symbol, dict(d.details)) for d in tc.decisions] == [
        (RiskRule.SYMBOL_CAP, RiskAction.TRIMMED, "CAP", {"weight": "0.3", "cap": "0.25"}),
        (RiskRule.SYMBOL_CAP, RiskAction.TRIMMED, "AAA", {"weight": "0.6", "cap": "0.5"}),
    ]
    well_formed(tc.decisions)


@pytest.mark.parametrize(
    ("weights", "why"),
    [
        ({"AAA": D("-0.1")}, "negative weight -0.1"),
        ({"AAA": D("NaN")}, "not a finite Decimal"),
        ({"AAA": 0.5}, "not a finite Decimal"),
        ({"AAA": D("0.5"), "BBB": D("0.5000001")}, "sum to 1.0000001"),
        ({"CAP": D("0.5"), "AAA": D("0.6")}, "sum to 1.1"),  # 0.85 only after trimming
        ({"": D("0.1")}, "invalid symbol"),
        ({"inve-b": D("0.5")}, "invalid symbol 'inve-b'"),  # would dodge the INVE-B cap
    ],
)
def test_rule6_bad_weights_rejected_before_trimming(weights: dict[str, object], why: str) -> None:
    tc = targets(status(), [trader("a", weights), trader("b", {"AAA": D(1)})])
    assert list(tc.targets) == ["b"]
    assert len(tc.decisions) == 1
    d = tc.decisions[0]
    assert (d.rule, d.action, d.trader_id) == (RiskRule.LONG_ONLY, RiskAction.REJECTED, "a")
    assert why in d.reason


def test_rule6_short_trader_delta_hidden_in_net_buy_blocks_symbol() -> None:
    p = plan(
        [("a", "AAA", -5), ("b", "AAA", 10), ("a", "EEE", 10)],
        [("AAA", Side.BUY, 5), ("EEE", Side.BUY, 10)],
    )
    oc = orders(p, holdings={"a": {"AAA": D(3)}})
    assert oc.blocked_symbols == frozenset({"AAA"})
    assert [a.net_order.symbol for a in oc.approved] == ["EEE"] and oc.dropped == ()
    (d,) = oc.decisions
    assert (d.rule, d.action, d.trader_id, d.symbol) == (
        RiskRule.LONG_ONLY,
        RiskAction.REJECTED,
        "a",
        "AAA",
    )
    assert dict(d.details) == {"delta": "-5", "held": "3"}
    well_formed(oc.decisions)


def test_rule6_short_delta_in_fully_netted_symbol_blocks_crossing() -> None:
    p = plan([("a", "AAA", -5), ("b", "AAA", 5)], [])  # no net order at all
    oc = orders(p, holdings={"a": {"AAA": D(4)}})
    assert oc.blocked_symbols == frozenset({"AAA"})
    assert [(d.rule, d.trader_id) for d in oc.decisions] == [(RiskRule.LONG_ONLY, "a")]
    assert orders(p, holdings={"a": {"AAA": D(5)}}).blocked_symbols == frozenset()


def test_rule6_net_sell_above_holdings_blocks_symbol() -> None:
    # Every trader delta is covered, but a corrupt short holding makes the total smaller.
    p = plan([("a", "AAA", -10)], [("AAA", Side.SELL, 10)])
    oc = orders(p, holdings={"a": {"AAA": D(10)}, "b": {"AAA": D(-5)}})
    assert oc.blocked_symbols == frozenset({"AAA"}) and oc.approved == oc.dropped == ()
    assert [(d.rule, d.details["held_total"]) for d in oc.decisions] == [(RiskRule.LONG_ONLY, "5")]


def test_rule7_cost_filter_threshold_buys_only() -> None:
    assert len(orders(BUY_AAA, "100").approved) == 1  # 10 / 2000 = 0.005 exactly
    oc = orders(BUY_AAA, "99.95")  # 10 / 1999
    assert oc.approved == () and oc.dropped == BUY_AAA.net_orders and not oc.blocked_symbols
    (d,) = oc.decisions
    assert (d.rule, d.action) == (RiskRule.COST_FILTER, RiskAction.DROPPED)
    assert dict(d.details) == {
        "cost_sek": "10",
        "notional_sek_rounded": "1999",
        "cost_share": "0.0050025",
        "max_cost_share": "0.005",
    }
    well_formed(oc.decisions)
    # An exit is never dropped for cost: 10 / 20 = 0.5.
    sell = plan([("a", "AAA", -1)], [("AAA", Side.SELL, 1)])
    assert len(orders(sell, "20", holdings={"a": {"AAA": D(1)}}).approved) == 1


def test_rule7_sell_without_proceeds_dropped_with_alert() -> None:
    sell = plan([("a", "AAA", -1)], [("AAA", Side.SELL, 1)])
    oc = orders(sell, "5", holdings={"a": {"AAA": D(1)}})  # commission 10 > notional 5
    assert oc.dropped == sell.net_orders
    assert [(d.rule, d.action) for d in oc.decisions] == [
        (RiskRule.COST_FILTER, RiskAction.DROPPED),
        (RiskRule.COST_FILTER, RiskAction.ALERT),
    ]
    assert "no proceeds" in oc.decisions[0].reason


def test_rule7_notional_rounding_to_zero_is_dropped() -> None:
    oc = orders(plan([("a", "AAA", 1)], [("AAA", Side.BUY, 1)]), "0.001")
    (d,) = oc.decisions
    assert (d.action, d.details["notional_sek"]) == (RiskAction.DROPPED, "0.001")
    assert "rounds to 0" in d.reason


def test_rule7_golden_foreign_buy() -> None:
    costs = CostConfig.model_validate(
        {
            "commission": {"XETR": {"currency": "EUR", "rate": "0.002", "minimum": "1"}},
            "slippage": {"default_bps": "0", "per_mic": {"XETR": "10"}},
            "fx": {"rate": "0.002", "minimum_sek": "20"},
        }
    )
    # BUY 10 EEE @ 100 EUR, fx 11: fill 100.1, notional 1001.00 EUR,
    # commission round2(0.002 x 1001.00 = 2.002) = 2.00 EUR (above the 1.00 minimum),
    # converted 1003.00 EUR = 11033.00 SEK, fx fee round2(0.002 x 11033.00 = 22.066) = 22.07
    # (above the 20 minimum). Cost = round2(2.00 x 11) + 22.07 = 44.07 SEK;
    # SEK notional 10 x 100 x 11 = 11000.00; share 44.07 / 11000 = 0.0040063636...
    p = plan([("a", "EEE", 10)], [("EEE", Side.BUY, 10)])
    prices, cap = {"EEE": D(100)}, D(10**6)
    ok = check_orders(status(), p, {}, prices, FX, INSTR, cap, "r", (), costs, CFG)
    assert len(ok.approved) == 1
    tight = CFG.model_copy(update={"max_cost_share": D("0.004")})
    oc = check_orders(status(), p, {}, prices, FX, INSTR, cap, "r", (), costs, tight)
    assert dict(oc.decisions[0].details) == {
        "cost_sek": "44.07",
        "notional_sek_rounded": "11000",
        "cost_share": "0.00400636",
        "max_cost_share": "0.004",
    }


def test_rule8_order_size_cap() -> None:
    assert len(orders(BUY_AAA, capital="4000").approved) == 1  # 2000 = 50% exactly
    p = plan([("a", "AAA", 21)], [("AAA", Side.BUY, 21)])
    oc = orders(p, capital="4000")
    (d,) = oc.decisions
    assert (d.rule, d.action) == (RiskRule.ORDER_SIZE, RiskAction.REJECTED)
    assert dict(d.details) == {"notional_sek": "2100", "limit_sek": "2000"}
    well_formed(oc.decisions)


@pytest.mark.parametrize(
    ("symbol", "capital", "clipped"),
    [("AAA", "4000", 20), ("AAA", "4199.99", 20), ("EEE", "4399", 1), ("AAA", "200", 1)],
)
def test_rule8_clips_an_oversized_sell(symbol: str, capital: str, clipped: int) -> None:
    sell = plan([("a", symbol, -21)], [(symbol, Side.SELL, 21)])
    oc = orders(sell, capital=capital, holdings={"a": {symbol: D(21)}})
    (order,) = oc.approved
    assert order.net_order == NetOrder(symbol, Side.SELL, D(clipped)) and oc.dropped == ()
    assert order.key == f"run1:{symbol}:SELL"
    assert kinds(oc.decisions) == [
        (RiskRule.ORDER_SIZE, RiskAction.TRIMMED),
        (RiskRule.ORDER_SIZE, RiskAction.ALERT),
    ]
    assert oc.decisions[0].details == oc.decisions[1].details
    assert oc.decisions[0].details["net_quantity"] == "21"
    rerun = orders(
        sell, capital=capital, holdings={"a": {symbol: D(21)}}, sent=frozenset({order.key})
    )
    assert [x.net_order for x in rerun.already_sent] == list(sell.net_orders)  # unclipped
    assert oc.decisions[0].details["clipped_quantity"] == str(clipped)
    well_formed(oc.decisions)


def test_rule8_sell_below_one_share_is_rejected_with_alert() -> None:
    sell = plan([("a", "AAA", -21)], [("AAA", Side.SELL, 21)])
    oc = orders(sell, capital="199.99", holdings={"a": {"AAA": D(21)}})
    assert oc.dropped == sell.net_orders and oc.approved == ()
    assert kinds(oc.decisions) == [
        (RiskRule.ORDER_SIZE, RiskAction.REJECTED),
        (RiskRule.ORDER_SIZE, RiskAction.ALERT),
    ]
    assert dict(oc.decisions[1].details) == {"notional_sek": "2100", "limit_sek": "99.995"}
    well_formed(oc.decisions)


def test_rule7_no_proceeds_uses_the_clipped_quantity() -> None:
    sell = plan([("a", "AAA", -21)], [("AAA", Side.SELL, 21)])
    hold = {"a": {"AAA": D(21)}}
    # 21 x 5 pays the commission of 10, the clipped 2 x 5 does not.
    assert orders(sell, "5", holdings=hold).approved
    oc = orders(sell, "5", holdings=hold, capital="20")
    assert oc.dropped == sell.net_orders and oc.approved == ()  # the original 21
    assert kinds(oc.decisions) == [
        (RiskRule.ORDER_SIZE, RiskAction.TRIMMED),
        (RiskRule.ORDER_SIZE, RiskAction.ALERT),
        (RiskRule.COST_FILTER, RiskAction.DROPPED),
        (RiskRule.COST_FILTER, RiskAction.ALERT),
    ]


def test_rule9_blocked_symbol_already_sent_is_still_reconciled() -> None:
    p = plan([("a", "AAA", -5), ("b", "AAA", 10)], [("AAA", Side.BUY, 5)])
    oc = orders(p, holdings={"a": {"AAA": D(3)}}, sent=frozenset({"run1:AAA:BUY"}))
    assert oc.blocked_symbols == frozenset({"AAA"})
    assert [a.key for a in oc.already_sent] == ["run1:AAA:BUY"]
    assert oc.approved == oc.dropped == ()
    assert [d.rule for d in oc.decisions] == [RiskRule.LONG_ONLY, RiskRule.IDEMPOTENCY]


def test_rule9_already_sent_is_reconciled_not_dropped() -> None:
    (ok,) = orders(BUY_AAA).approved
    assert ok.key == "run1:AAA:BUY" and ok.net_order == BUY_AAA.net_orders[0]
    # Even an order that now fails rule 8 must be reconciled, not treated as unsent.
    oc = orders(BUY_AAA, sent=frozenset({"run1:AAA:BUY"}), capital="100")
    assert oc.approved == oc.dropped == ()
    assert oc.already_sent == (ok,)
    assert [(d.rule, d.action, d.details["key"]) for d in oc.decisions] == [
        (RiskRule.IDEMPOTENCY, RiskAction.REJECTED, "run1:AAA:BUY")
    ]
    assert len(orders(BUY_AAA, sent=frozenset({"run1:AAA:SELL"})).approved) == 1


SELL_AAA = plan([("a", "AAA", -5)], [("AAA", Side.SELL, 5)])


@pytest.mark.parametrize(
    ("prices", "fx", "instr", "match"),
    [
        ({}, FX, INSTR, "AAA: missing price"),
        ({"AAA": D(0)}, FX, INSTR, "AAA: price must be > 0"),
        ({"AAA": D(1)}, {"AAA": D("NaN")}, INSTR, "AAA: fx must be a finite"),
        ({"AAA": D(1)}, {"AAA": D(2)}, INSTR, "AAA: fx for a SEK instrument must be 1"),
        ({"AAA": D(1)}, FX, {}, "AAA: missing instrument"),
        ({"AAA": D(1)}, FX, {"AAA": ("XLON", "GBP")}, "AAA: no commission rule"),
        ({"AAA": D(1)}, FX, {"AAA": ("XSTO", "EUR")}, "AAA: XSTO trades in SEK"),
    ],
)
def test_inputs_validated_for_every_net_order_symbol(
    prices: dict[str, D], fx: dict[str, D], instr: dict[str, tuple[str, str]], match: str
) -> None:
    holdings = {"a": {"AAA": D(5)}}
    with pytest.raises(ValueError, match=match):
        check_orders(status(), SELL_AAA, holdings, prices, fx, instr, D(1), "r", (), COSTS, CFG)


@pytest.mark.parametrize(
    "rows, nets, match",
    [
        ([("a", 5), ("a", 5)], [(Side.BUY, 10)], "duplicate order of a in AAA"),
        ([("a", 5), ("b", 5)], [(Side.BUY, 11)], "AAA: net BUY 11 differs"),
        ([("a", 5), ("b", -8)], [(Side.BUY, 3)], "AAA: net BUY 3 differs"),
        ([], [(Side.BUY, 1)], "AAA: net BUY 1 differs"),
        ([("a", 5)], [], r"no net order for the trader deltas of \['AAA'\]"),
    ],
)
def test_net_orders_must_match_the_trader_deltas(
    rows: list[tuple[str, int]], nets: list[tuple[Side, int]], match: str
) -> None:
    p = plan([(t, "AAA", q) for t, q in rows], [("AAA", side, q) for side, q in nets])
    with pytest.raises(ValueError, match=match):
        orders(p, holdings={"b": {"AAA": D(8)}})
    assert orders(p, st=status(data_complete=False)).halted  # never masks a halt


def test_zero_net_symbol_needs_no_market_inputs() -> None:
    netted = plan([("a", "AAA", -5), ("b", "AAA", 5)], [])
    oc = check_orders(status(), netted, {"a": {"AAA": D(5)}}, {}, {}, {}, D(1), "r", (), COSTS, CFG)
    assert not oc.halted and oc.decisions == () and not oc.blocked_symbols


def test_input_validation() -> None:
    with pytest.raises(ValueError, match="capital_sek"):
        orders(BUY_AAA, capital="0")
    with pytest.raises(ValueError, match="unique"):
        targets(status(), [trader("a", {}), trader("a", {})])
    with pytest.raises(ValueError, match="nav_peak"):
        status(nav=D(101))
    with pytest.raises(ValueError, match="finite"):
        trader("a", {}, nav="Infinity")
