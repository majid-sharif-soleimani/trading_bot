"""Rule 8 clips oversized sells; the rest is sold on later sessions (hand-checked)."""

from collections import Counter
from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import weekdays
from multi_helpers import limits, run, series, trader

from tradingbot.backtest.corporate_actions import CorporateActions, Split
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.domain.side import Side
from tradingbot.risk import RiskAction, RiskRule

DAYS = weekdays(date(2024, 1, 2), date(2024, 1, 12))  # Tue 2 Jan .. Fri 12 Jan
D0, D1, D2, D3, D4, D5, D6, D7, D8 = DAYS  # weekly decisions: D0 and D3 (Friday)
Price = str | tuple[str, str] | None


def fills(r: MultiResult) -> list[tuple[date, str, int]]:
    return [(f.session, f.side.value, int(f.quantity)) for f in r.fills]


def sold(r: MultiResult) -> dict[date, int]:
    return {d: q for d, side, q in fills(r) if side == "SELL"}


def notes(r: MultiResult) -> list[tuple[date, int, str]]:
    return [(n.note.session, int(n.note.quantity), n.note.reason.value) for n in r.order_notes]


def clips(r: MultiResult) -> dict[date, tuple[RiskAction, ...]]:
    return {
        x.decision_date: actions
        for x in r.risk_runs
        if (actions := tuple(d.action for d in x.decisions if d.rule is RiskRule.ORDER_SIZE))
    }


def leave(
    schedule: Schedule,
    prices: list[Price],
    plan: dict[date, dict[str, str]] | None = None,
    ratio: str = "",
    risk: dict[str, str] | None = None,
) -> MultiResult:
    """One trader buys 200 at 100 on D1 (20 % of capital); orders are capped at 25 %."""
    days = DAYS[: len(prices)]
    actions = {"AAA": CorporateActions(splits=(Split("AAA", D5, D(ratio)),))} if ratio else {}
    return run(
        [trader("a", {D0: {"AAA": "0.2"}} | (plan or {}), "1", ["AAA"], schedule)],
        days,
        {"AAA": series(days, prices)},
        risk=limits(**{"max_order_share": "0.25"} | (risk or {})),
        actions=actions,
    )


K: Price = "1000"
RISE: list[Price] = ["100", "100", "100", K]  # D3: 200 x 1000 + 79 990 = 279 990, 69 shares fit
EXIT: dict[date, dict[str, str]] = {D1: {"AAA": "0.2001"}, D3: {}}  # D1 keeps the 200
CLIPPED = (RiskAction.TRIMMED, RiskAction.ALERT)


def test_60_percent_exit_of_a_weekly_trader_takes_two_sessions() -> None:
    days = DAYS[:7]
    r = run(
        [trader("a", {D0: {"AAA": "0.45"}, D3: {}}, "1", ["AAA"], Schedule.WEEKLY)],
        days,
        {"AAA": series(days, ["100", "100", "100", "200", "200", "200", "200"])},
        risk=limits(max_order_share="0.5"),
    )
    # 450 x 200 = 90 000 of 144 977.50 (62 %); half of it is 72 488.75 = 362 shares.
    assert fills(r) == [(D1, "BUY", 450), (D4, "SELL", 362), (D5, "SELL", 88)]
    assert clips(r) == {D3: CLIPPED} and notes(r) == []
    assert not r.trader_equity["a"][-1].positions
    (run_,) = (x for x in r.risk_runs if (x.decision_date, x.stage) == (D3, "orders"))
    trim, _ = run_.decisions
    assert dict(trim.details) == {
        "notional_sek": "90000", "limit_sek": "72488.75",
        "net_quantity": "450", "clipped_quantity": "362",
    }  # fmt: skip


@pytest.mark.parametrize("schedule", [Schedule.WEEKLY, Schedule.DAILY])
def test_an_ordinary_exit_never_sells_twice(schedule: Schedule) -> None:
    r = leave(schedule, [*RISE, K, K, K, K, K], EXIT)
    assert sold(r) == {D4: 69, D5: 69, D6: 62}
    assert clips(r) == {D3: CLIPPED, D4: CLIPPED}
    # A daily trader decides again and replaces the rest by the same sale.
    daily = [(D4, 131, "cancelled_replaced"), (D5, 62, "cancelled_replaced")]
    assert notes(r) == (daily if schedule is Schedule.DAILY else [])


def test_a_new_decision_cancels_the_rest() -> None:
    r = leave(Schedule.DAILY, [*RISE, K, K, K], EXIT | {D4: {"AAA": "0.5"}})
    # D4: NAV 279 955.50 x 0.5 = 139 shares, 131 are left.
    assert fills(r)[1:] == [(D4, "SELL", 69), (D5, "BUY", 8)]
    assert notes(r) == [(D4, 131, "cancelled_replaced")]


@pytest.mark.parametrize("over", [{"trader_max_drawdown": "0.2"}, {"system_max_drawdown": "0.2"}])
@pytest.mark.parametrize(
    ("missing", "expected", "deferred"),
    [
        ((), {D4: 78, D5: 78, D6: 44}, []),
        ((D4,), {D5: 78, D6: 78, D7: 44}, [(D4, 78, "deferred_no_bar")]),
        ((D5,), {D4: 78, D6: 78, D7: 44}, [(D5, 78, "deferred_no_bar")]),
    ],
)
def test_rule_3_and_rule_4_exits_are_clipped_and_replanned_until_flat(
    over: dict[str, str],
    missing: tuple[date, ...],
    expected: dict[date, int],
    deferred: list[tuple[date, int, str]],
) -> None:
    late: list[Price] = [None if d in missing else "700" for d in DAYS[4:]]
    r = leave(Schedule.ONCE, ["100", "100", K, "700", *late], risk=over)
    # D3: 79 990 + 140 000 = 219 990 is 21 % below 279 990; 54 997.50 / 700 = 78 shares.
    assert (r.trips.system or r.trips.traders["a"]) == D3
    assert sold(r) == expected
    assert not r.trader_equity["a"][-1].positions
    assert [n for n in notes(r) if n[2] == "deferred_no_bar"] == deferred
    cancelled = [n[1] for n in notes(r) if n[2] != "deferred_no_bar"]
    assert cancelled == [122, 44]


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"trader_max_drawdown": "0.1"}, "cancelled_replaced"),
        ({"system_max_drawdown": "0.1"}, "halt_cancelled"),
    ],
)
def test_a_trip_cancels_the_rest_of_an_ordinary_exit(over: dict[str, str], reason: str) -> None:
    r = leave(Schedule.WEEKLY, [*RISE, ("1000", "700"), "700", "700", "700"], EXIT, risk=over)
    # D4: 148 955.50 + 131 x 700 = 240 655.50, 14 % down; a quarter of it is 85 shares.
    assert notes(r)[0] == (D4, 131, reason)
    assert sold(r) == {D4: 69, D5: 85, D6: 46}


def test_a_missing_bar_defers_the_sale_and_is_noted_once() -> None:
    r = leave(Schedule.WEEKLY, [*RISE, None, None, K, K, K], EXIT)
    assert sold(r) == {D6: 69, D7: 69, D8: 62}
    assert notes(r) == [(D4, 69, "deferred_no_bar")]
    r = leave(Schedule.WEEKLY, [*RISE, K, None, K, K], EXIT)
    assert sold(r) == {D4: 69, D6: 69, D7: 62}
    assert notes(r) == [(D5, 69, "deferred_no_bar")]


def test_split_rescales_today_and_the_rest() -> None:
    # Before the D5 open 131 are left: 69 for today, 62 held back.
    r = leave(Schedule.WEEKLY, [*RISE, K, "500", "500", "500"], EXIT, "2")
    assert sold(r) == {D4: 69, D5: 138, D6: 124}
    # 13.1, 6.9 and 6.2 shares: 13 are left, 6 for today, so 7 are held back (6 at 25 %).
    big: Price = "10000"
    r = leave(Schedule.WEEKLY, [*RISE, K, big, big, big], EXIT, "0.1")
    assert sold(r) == {D4: 69, D5: 6, D6: 6, D7: 1}
    assert not r.trader_equity["a"][-1].positions and notes(r) == []


def test_the_rest_is_unfilled_at_the_end() -> None:
    r = leave(Schedule.WEEKLY, [*RISE, K, K], EXIT)
    assert sold(r) == {D4: 69, D5: 69}
    assert notes(r) == [(D5, 62, "unfilled_at_end")]
    r = leave(Schedule.WEEKLY, [*RISE, K, None], EXIT)  # today's 69 and the rest are one note
    assert notes(r) == [(D5, 131, "unfilled_at_end")]


def test_several_sellers_and_crossing_with_the_rest() -> None:
    r = run(
        [
            trader("a", {D0: {"AAA": "0.5"}, D3: {}}, "0.3", ["AAA"], Schedule.WEEKLY),
            trader("b", {D0: {"AAA": "0.25"}, D3: {}}, "0.3", ["AAA"], Schedule.WEEKLY),
            trader("c", {D0: {}, D3: {"AAA": "0.5"}, D4: {"AAA": "0.9"}}, "0.4", ["AAA"]),
        ],
        DAYS,
        {"AAA": series(DAYS, [*RISE, K, K, K, K, K])},
        risk=limits(max_order_share="0.25"),
    )
    # a holds 150, b 75; D3 capital 302 488.75, so 75 shares fit. c buys 20, then 16.
    # D4: 95 of 150/75 = 63 + 32. D5: 91 of 87/43 = 61 + 30. D6: the rest.
    by_day: Counter[tuple[date, str, str, str]] = Counter()
    for f in r.trader_fills:
        if f.session > D1:
            by_day[f.session, f.part.trader_id, f.part.side.value, f.kind] += int(f.part.quantity)
    assert sold(r) == {D4: 75, D5: 75, D6: 39}
    sells = {
        (d, t): sum(q for k, q in by_day.items() if k[:3] == (d, t, "SELL"))
        for d in (D4, D5, D6)
        for t in "ab"
    }
    assert sells == {
        (D4, "a"): 63, (D4, "b"): 32, (D5, "a"): 61, (D5, "b"): 30, (D6, "a"): 26, (D6, "b"): 13,
    }  # fmt: skip
    buys = {k: q for k, q in by_day.items() if k[2] == Side.BUY.value}
    assert buys == {(D4, "c", "BUY", "internal"): 20, (D5, "c", "BUY", "internal"): 16}
    assert notes(r) == []
