"""Risk rules inside the multi-trader engine: trips, capital cap, drops."""

from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import bar, cost_config, flat_bars, fx_series, weekdays
from multi_helpers import Script, limits, run, series, trader

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_types import EngineTrader, MultiResult
from tradingbot.domain.market import Instrument
from tradingbot.risk import (
    RiskAction,
    RiskDecision,
    RiskRule,
    SystemStatus,
    TraderRiskInput,
    check_targets,
)

DAYS = weekdays(date(2024, 1, 2), date(2024, 1, 12))
D0, D1, D2, D3, D4, D5, D6 = DAYS[:7]


def fills(r: MultiResult) -> list[tuple[date, str, str, int]]:
    return [(f.session, f.symbol, f.side.value, int(f.quantity)) for f in r.fills]


def notes(r: MultiResult) -> list[tuple[date, str, str, str]]:
    return [
        (n.note.session, n.trader_id, n.note.symbol, n.note.reason.value) for n in r.order_notes
    ]


def decisions(r: MultiResult, day: date, stage: str = "targets") -> tuple[RiskDecision, ...]:
    (found,) = (x for x in r.risk_runs if x.decision_date == day and x.stage == stage)
    assert found.run_key == f"r:{day}"
    return found.decisions


def calls(t: EngineTrader) -> list[date]:
    assert isinstance(t.strategy, Script)
    return t.strategy.calls


def test_rule_3_trip_sells_until_flat_and_stays_disabled() -> None:
    days = DAYS[:7]
    a = trader("a", {D0: {"AAA": "0.5", "CCC": "0.5"}}, "0.5", ["AAA", "CCC"])
    b = trader("b", {D0: {"BBB": "0.1"}}, "0.5", ["BBB"])
    r = run(
        [a, b],
        days,
        {
            "AAA": series(days, ["100", "100", ("100", "70"), None, "70", "300", "300"]),
            "BBB": flat_bars(days, "50"),
            "CCC": series(days, ["100", "100", ("100", "75"), "75", None, "75", "75"]),
        },
        risk=limits(trader_max_drawdown="0.2"),
    )
    assert r.trips.system is None and dict(r.trips.traders) == {"a": D2}
    assert [(d.rule, d.action, d.trader_id) for d in decisions(r, D2)] == [
        (RiskRule.TRADER_DRAWDOWN, RiskAction.DISABLED, "a")
    ]
    # D3: CCC sold; AAA has no bar, its sell is carried (it cannot be replanned) to D4.
    mine = [f for f in fills(r) if f[1] != "BBB" and f[0] > D2]
    assert [f[:3] for f in mine] == [(D3, "CCC", "SELL"), (D4, "AAA", "SELL")]
    assert (D3, "a", "AAA", "deferred_no_bar") in notes(r)
    assert not any(n[3].startswith("cancelled") and n[1] == "a" and n[0] > D2 for n in notes(r))
    flat = next(p for p in r.trader_equity["a"] if p.session == D4)
    assert not flat.positions
    # Never asked again, no re-entry after the recovery; b is not affected.
    assert calls(a) == [D0, D1] and calls(b) == days[:-1]
    assert r.trader_equity["a"][-1].total_value_sek == flat.total_value_sek
    # Replanned and logged each session until flat, then silent.
    assert [len(decisions(r, d)) for d in days] == [0, 0, 1, 1, 0, 0, 0]


def test_rule_3_trip_of_a_flat_trader_cancels_its_pending_buy() -> None:
    days = DAYS[:5]
    r = run(
        [trader("a", {D0: {"AAA": "0.8"}, D1: {"CCC": "0.5"}}, "1", ["AAA", "CCC"])],
        days,
        {
            "AAA": series(days, ["100", "100", "60", "60", "60"]),
            "CCC": series(days, ["100", "100", None, "100", "100"]),
        },
        risk=limits(trader_max_drawdown="0.2"),
    )
    # AAA is sold 40 % lower at the D2 open; the CCC buy of the same decision never happens.
    assert dict(r.trips.traders) == {"a": D2} and len(decisions(r, D2)) == 1
    assert fills(r) == [(D1, "AAA", "BUY", 800), (D2, "AAA", "SELL", 800)]
    assert notes(r)[-1] == (D2, "a", "CCC", "cancelled_replaced")


def test_rule_8_clipped_exit_alerts_and_is_replanned() -> None:
    days = DAYS[:6]
    r = run(
        [
            trader("a", {D0: {"AAA": "0.8"}}, "0.5", ["AAA"], Schedule.ONCE),
            trader("b", {D0: {}}, "0.5", ["AAA"], Schedule.ONCE),
        ],
        days,
        {"AAA": series(days, ["100", "100", "300", "230", "140", "140"])},
        risk=limits(trader_max_drawdown="0.2", max_order_share="0.5"),
    )
    # a holds 400. D3: NAV 102 000 after 130 000 trips; the exit of 92 000 is above half of
    # 151 980, so 330 x 230 = 75 900 goes first. D4: the replanned rest of 70 passes.
    assert dict(r.trips.traders) == {"a": D3}
    alerts = [d.action for d in decisions(r, D3, "orders")]
    assert alerts == [RiskAction.TRIMMED, RiskAction.ALERT]
    assert decisions(r, D4, "orders") == ()
    assert notes(r) == [(D4, "a", "AAA", "cancelled_replaced")]
    assert fills(r) == [
        (D1, "AAA", "BUY", 400), (D4, "AAA", "SELL", 330), (D5, "AAA", "SELL", 70),
    ]  # fmt: skip


def test_rule_4_trip_liquidates_everyone_then_stays_in_cash() -> None:
    days = DAYS[:7]
    a = trader("a", {D0: {"AAA": "0.9"}}, "0.5", ["AAA"])
    b = trader("b", {D0: {"CCC": "0.5"}, D1: {"CCC": "0.5", "DDD": "0.4"}}, "0.5", ["CCC", "DDD"])
    w = trader("w", {D0: {"DDD": "0.5"}}, "0", ["DDD"], Schedule.ONCE)
    r = run(
        [a, b, w],
        days,
        {
            "AAA": series(days, ["100", "100", ("100", "50"), "50", "90", "100", "100"]),
            "CCC": series(days, ["100", "100", "100", None, "100", "100", "100"]),
            "DDD": series(days, ["50", "50", None, "50", "50", "50", "50"]),
        },
        risk=limits(system_max_drawdown="0.15"),
        actions={"AAA": CorporateActions((Dividend("AAA", D3, D("80")),))},
    )
    # D2 close: a lost 22 500 of 100 000.
    assert r.trips.system == D2 and not r.trips.traders
    assert [(d.rule, d.action) for d in decisions(r, D2)] == [
        (RiskRule.SYSTEM_DRAWDOWN, RiskAction.HALTED),
        (RiskRule.SYSTEM_DRAWDOWN, RiskAction.ALERT),
    ]
    # b's deferred DDD buy is cancelled; everything is sold at the next open with a bar.
    assert [n for n in notes(r) if n[3] == "halt_cancelled"] == [
        (D2, "b", "DDD", "halt_cancelled"),
    ]
    late = [f[:3] for f in fills(r) if f[0] > D2]
    assert late == [(D3, "AAA", "SELL"), (D4, "CCC", "SELL")]
    assert all(not p[-1].positions for p in r.trader_equity.values())
    # The D3 dividend (449 * 80) recovers the index, but the latch is never cleared.
    d3 = next(p for p in r.equity_curve if p.session == D3)
    assert d3.total_value_sek > 100000
    assert r.equity_curve[-1].total_value_sek > 100000
    for day in days[3:]:
        found = decisions(r, day)
        assert {d.rule for d in found} == {RiskRule.SYSTEM_DRAWDOWN}
        assert found[0].details["latched"] == "true"
    assert calls(a) == calls(b) == [D0, D1] and calls(w) == [D0]
    assert [e.event.amount for e in r.cash_events] == [D("35920.00")]


def test_rule_4_covers_every_holder_whatever_its_schedule() -> None:
    days = DAYS[:5]
    traders = [
        trader("off", {D0: {"AAA": "1"}}, "0.2", ["AAA"], Schedule.ONCE),
        trader("day", {D0: {"AAA": "1"}}, "0.4", ["AAA"], Schedule.DAILY),
        trader("mon", {D0: {"CCC": "1"}}, "0.3", ["CCC"], Schedule.MONTHLY),
    ]
    r = run(
        traders,
        days,
        {
            "AAA": series(days, ["100", "100", "60", "60", "60"]),
            "CCC": flat_bars(days, "100"),
        },
        risk=limits(system_max_drawdown="0.15", trader_max_drawdown="0.2"),
    )
    assert r.trips.system == D2 and set(r.trips.traders) == {"off", "day"}
    assert [f[:3] for f in fills(r) if f[0] > D2] == [(D3, "AAA", "SELL"), (D3, "CCC", "SELL")]
    assert all(not p[-1].positions for p in r.trader_equity.values())


def test_trip_on_the_last_session_is_recorded_without_orders() -> None:
    days = DAYS[:3]
    r = run(
        [trader("a", {D0: {"AAA": "0.9"}}, "1", ["AAA"], Schedule.ONCE)],
        days,
        {"AAA": series(days, ["100", "100", "50"])},
        risk=limits(system_max_drawdown="0.15", trader_max_drawdown="0.2"),
    )
    assert r.trips.system == D2 and dict(r.trips.traders) == {"a": D2}
    assert [(x.decision_date, x.stage) for x in r.risk_runs][-1] == (D2, "targets")
    assert len(r.fills) == 1


@pytest.mark.parametrize("close, tripped", [("75.05", False), ("75.04", True)])
def test_limit_exactly_reached_does_not_trip(close: str, tripped: bool) -> None:
    days = DAYS[:3]
    r = run(
        [trader("a", {D0: {"AAA": "0.8"}}, "1", ["AAA"], Schedule.ONCE)],
        days,
        {"AAA": series(days, ["100", "100", ("100", close)])},
        risk=limits(trader_max_drawdown="0.2"),
    )
    # 800 shares, cash 19 960: exactly 80 000 at 75.05.
    assert bool(r.trips.traders) is tripped


def test_drawdown_exactly_at_the_limit_is_not_rounded_past_it() -> None:
    days = DAYS[:4]
    r = run(
        [trader("a", {D0: {"AAA": "0.3334"}}, "1", ["AAA"], Schedule.ONCE)],
        days,
        {"AAA": series(days, ["100", "100", "310", "208.02"])},
        capital="30000",
        risk=limits(trader_max_drawdown="0.2", system_max_drawdown="0.2"),
    )
    # 100 shares, cash 19 990: 50 990 then 40 792 = 0.8 x 50 990. Divided by the start of
    # 30 000 both would be rounded.
    assert [p.total_value_sek for p in r.equity_curve[2:]] == [D("50990.00"), D("40792.00")]
    assert r.trips.system is None and not r.trips.traders
    assert all(not x.decisions for x in r.risk_runs)


def test_probe_with_empty_weights_decides_nothing_when_nothing_trips() -> None:
    # The engine discards this call, so it must never hold a decision worth recording, even
    # with holdings far above the capital cap and drawdowns exactly at the limits.
    status = SystemStatus(False, True, True, True, D(85), D(100))
    cfg = limits(trader_max_drawdown="0.2", system_max_drawdown="0.15",
                 max_symbol_capital_share="0.4", max_symbol_weight="0.1")  # fmt: skip
    inputs = [TraderRiskInput(t, {}, D(80), D(100), D(500)) for t in "ab"]
    held = {"a": {"AAA": D(500)}, "b": {"AAA": D(400), "CCC": D(100)}}
    check = check_targets(status, inputs, cfg, held_sek=held, capital_sek=D(1000))
    assert check.decisions == () and not check.newly_disabled
    assert not (check.halted or check.liquidate or check.system_trip)


def test_capital_cap_counts_unallocated_and_scales_both_traders() -> None:
    days = DAYS[:2]
    r = run(
        [trader(t, {D0: {"AAA": "0.6"}}, "0.4", ["AAA"]) for t in "ab"],
        days,
        {"AAA": flat_bars(days, "100")},
        risk=limits(max_symbol_capital_share="0.4"),
    )
    # Planned 2 * 0.6 * 40 000 = 48 000 above 0.4 * 100 000 (20 000 of it unallocated):
    # scaled to 0.5 each = 200 shares each.
    found = decisions(r, D0)
    assert [(d.action, d.trader_id, d.details["scaled_weight"]) for d in found] == [
        (RiskAction.TRIMMED, "a", "0.5"), (RiskAction.TRIMMED, "b", "0.5"),
    ]  # fmt: skip
    assert fills(r) == [(D1, "AAA", "BUY", 400)]


def test_capital_cap_counts_the_holdings_of_traders_not_deciding() -> None:
    days = DAYS[:3]
    r = run(
        [
            trader("a", {D0: {"AAA": "0.7"}}, "0.5", ["AAA"], Schedule.ONCE),
            trader("b", {D0: {}, D1: {"AAA": "0.4"}}, "0.5", ["AAA"]),
        ],
        days,
        {"AAA": flat_bars(days, "100")},
        risk=limits(max_symbol_capital_share="0.4"),
    )
    # a holds 350 * 100 = 35 000; capital is 99 982.50 after its commission of 17.50.
    (d,) = decisions(r, D1)
    assert d.trader_id == "b" and D(d.details["held_sek"]) == 35000
    assert D(d.details["limit_sek"]) == D("0.4") * D("99982.50")
    assert fills(r) == [(D1, "AAA", "BUY", 350), (D2, "AAA", "BUY", 49)]


def test_capital_cap_counts_carried_pending_buys() -> None:
    days = DAYS[:4]
    r = run(
        [
            trader("a", {D0: {"CCC": "1"}}, "0.4", ["CCC"], Schedule.ONCE),
            trader("b", {D0: {}, D1: {"CCC": "0.5"}, D2: {}}, "0.5", ["CCC"]),
        ],
        days,
        {"CCC": series(days, ["100", None, "100", "100"])},
        risk=limits(max_symbol_capital_share="0.4"),
    )
    # a holds nothing yet, but its buy of 400 waits for a bar: no room is left for b.
    (d,) = decisions(r, D1)
    assert (d.trader_id, d.symbol, d.action) == ("b", "CCC", RiskAction.TRIMMED)
    assert (D(d.details["held_sek"]), D(d.details["scaled_weight"])) == (40000, 0)
    assert [f[:3] for f in fills(r)] == [(D2, "CCC", "BUY")]


@pytest.mark.parametrize(
    "over, weight, rule",
    [
        ({"max_order_share": "0.3"}, "0.5", RiskRule.ORDER_SIZE),
        ({"max_cost_share": "0.005"}, "0.01", RiskRule.COST_FILTER),
    ],
)
@pytest.mark.parametrize("has_bar", [True, False])
def test_orders_dropped_by_rules_7_and_8_are_not_carried(
    over: dict[str, str], weight: str, rule: RiskRule, has_bar: bool
) -> None:
    days = DAYS[:4]
    r = run(
        [trader("a", {D0: {"AAA": weight}}, "1", ["AAA"], Schedule.ONCE)],
        days,
        {"AAA": series(days, ["100", "100" if has_bar else None, "100", "100"])},
        risk=limits(**over),
    )
    assert [d.rule for d in decisions(r, D0, "orders")] == [rule]
    assert fills(r) == [] and notes(r) == [(D1, "a", "AAA", "dropped_by_risk")]
    assert decisions(r, D1, "orders") == ()


def test_dropped_market_order_keeps_the_cross() -> None:
    days = DAYS[:3]
    r = run(
        [
            trader("a", {D0: {"AAA": "0.6"}, D1: {}}, "0.3", ["AAA"]),
            trader("b", {D0: {}, D1: {"AAA": "0.8"}}, "0.7", ["AAA"]),
        ],
        days,
        {"AAA": flat_bars(days, "100")},
        risk=limits(max_order_share="0.2"),
    )
    # D1: a sells 180, b buys 560: the net buy of 380 is above 20 % of capital.
    assert fills(r) == [(D1, "AAA", "BUY", 180)]
    assert [(f.kind, f.part.trader_id, int(f.part.quantity)) for f in r.trader_fills][1:] == [
        ("internal", "b", 180), ("internal", "a", 180),
    ]  # fmt: skip
    (n,) = r.order_notes
    assert (n.trader_id, n.note.reason.value, int(n.note.quantity), int(n.filled)) == (
        "b", "dropped_by_risk", 560, 180,
    )  # fmt: skip
    assert r.funding["b"].requested == 0  # risk drops are no funding shortfall


def test_rule_6_rejected_decider_keeps_holdings_and_loses_pending() -> None:
    days = DAYS[:4]
    # A symbol the risk rules do not accept makes the whole target invalid.
    low = Instrument("low", "SE0000108656", "XSTO", "SEK")
    ok = Instrument("CCC", "SE0000108656", "XSTO", "SEK")
    r = run_multi_backtest(
        traders=[trader("a", {D0: {"CCC": "0.5"}, D1: {"low": "1"}}, "1", ["CCC", "low"])],
        risk_config=limits(),
        run_id="r",
        instruments=[low, ok],
        bars={"low": flat_bars(days, "10"), "CCC": [bar(D0, "100"), bar(D2, "100")]},
        fx_rates=fx_series(days, "10"),
        sessions=days,
        start=D0,
        end=days[-1],
        initial_cash_sek=D(100000),
        cost_config=cost_config(),
    )
    (d, *_) = decisions(r, D1)
    assert (d.rule, d.action, d.trader_id) == (RiskRule.LONG_ONLY, RiskAction.REJECTED, "a")
    assert (D1, "a", "CCC", "cancelled_replaced") in notes(r) and fills(r) == []
