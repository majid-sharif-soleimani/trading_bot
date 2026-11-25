"""Dated allocations: share changes, capital transfers, flow-adjusted indices and metrics."""

import random
from collections import Counter
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from functools import cache
from unittest.mock import patch

import pytest
from engine_helpers import flat_bars, fx_series, weekdays
from ledger_helpers import IDS, entries, market_of
from multi_helpers import Script, limits, run, series, trader
from test_multi_engine_random import SEEDS, AuditedRun, check_invariants, data, traders

from tradingbot.backtest import multi_engine
from tradingbot.backtest.costs import CostConfig
from tradingbot.backtest.engine import Schedule
from tradingbot.backtest.metrics import curve_metrics, flow_adjusted, low_capital_sessions
from tradingbot.backtest.multi_books import Index
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_ledger import (
    ReconciliationError,
    check_broker_id_length,
    reconcile_run,
    record_run,
)
from tradingbot.backtest.multi_pnl import MarketData, PnlError, decompose_run
from tradingbot.backtest.multi_report import report_run
from tradingbot.backtest.multi_types import EngineTrader, MultiResult

DAYS = weekdays(date(2024, 1, 2), date(2024, 1, 10))
D0, D1, D2, D3, D4, D5, D6 = DAYS
ONCE = Schedule.ONCE
FREE = CostConfig.model_validate(
    {
        "commission": {"XSTO": {"currency": "SEK", "rate": "0", "minimum": "0"}},
        "slippage": {"default_bps": "0"},
        "fx": {"rate": "0", "minimum_sek": "0"},
    }
)
FX = fx_series(DAYS, "10")
AAA = {"AAA": flat_bars(DAYS, "100")}


def moves(r: MultiResult) -> list[tuple[date, str, str]]:
    return [(x.session, x.trader_id, str(x.amount)) for x in r.transfers]


def fills(r: MultiResult, tid: str) -> list[tuple[date, str, int]]:
    mine = [f for f in r.trader_fills if f.part.trader_id == tid]
    return [(f.session, f.part.side.value, int(f.part.quantity)) for f in mine]


def dues(r: MultiResult) -> dict[str, str]:
    return {t: str(x) for t, x in r.dues.items()}


def calls(t: EngineTrader) -> list[date]:
    assert isinstance(t.strategy, Script)
    return t.strategy.calls


def posted(r: MultiResult, market: MarketData) -> dict[str, str]:
    """Record, reconcile and value the run; returns the transfer postings: id -> cash amount."""
    postings = record_run(r, IDS)
    reconcile_run(r, entries(postings), IDS)
    decompose_run(r, entries(postings), IDS, market)
    kinds, first = ("deposit", "withdrawal"), r.equity_curve[0].session
    return {
        p.event.broker_id or "": f"{e.lines[0].account.trader_id} {e.lines[0].amount}"
        for p in postings
        for e in p.entries
        if p.event.event_type in kinds and e.entry_date > first
    }


def eur_release() -> tuple[MultiResult, list[EngineTrader], MarketData]:
    """50/50 -> 70/30; b holds EUR and BBB has no bar on D3, so it pays in two parts."""
    bars = AAA | {"BBB": series(DAYS, ["50", "50", "50", None, "50", "50", "55"])}
    both = [
        trader("a", {D0: {}, D3: {"AAA": "0.5"}}, "0.5", ["AAA"], ONCE, {D2: "0.7"}),
        trader("b", {D0: {"BBB": "0.9"}}, "0.5", ["BBB"], ONCE, {D2: "0.3"}),
    ]
    r = run(both, DAYS, bars)
    return r, both, MarketData(bars, FX)


def test_share_change_with_a_eur_position_released_in_two_parts() -> None:
    r, both, market = eur_release()
    # D1: b buys 90 BBB: 45 000 + 30 + 20 SEK, cash 4950. D2 total: 50 000 + 49 950 = 99 950;
    # entitlements 69 965 and 29 985, so 19 965 moves. b sizes 0.9 x 29 985 / 500 = 53 shares.
    # D3: no bar, b pays its 4950. D4: 37 shares give 1847 EUR = 18 470 - 20; 15 015 is left due.
    assert moves(r) == [
        (D3, "b", "-4950.00"), (D3, "a", "4950.00"),
        (D4, "b", "-15015.00"), (D4, "a", "15015.00"),
    ]  # fmt: skip
    assert fills(r, "b") == [(D1, "BUY", 90), (D4, "SELL", 37)]
    # a decides at every close it is funded: 0.5 x 54 950, then 0.5 x 69 951.30 / 100 = 349.
    assert fills(r, "a") == [(D4, "BUY", 274), (D5, "BUY", 75)]
    assert [calls(t) for t in both] == [[D0, D3, D4], [D0, D2]]
    assert dues(r) == {"a": "0.00", "b": "0.00"}
    b = r.trader_equity["b"]
    assert [p.cash["SEK"] for p in b[2:5]] == [D("4950.00"), D("0.00"), D("3435.00")]
    expected = {
        f"r:{d}:SEK:{t}:{kind}": f"{owner} {amount}"
        for d, x in ((D3, "4950.00"), (D4, "15015.00"))
        for t, kind, owner, amount in (
            ("b", "withdrawal", "b", "-" + x), ("b", "contra", "unallocated", x),
            ("a", "contra", "unallocated", "-" + x), ("a", "deposit", "a", x),
        )
    }  # fmt: skip
    assert list(posted(r, market).items()) == list(expected.items())  # withdrawals first


def test_metrics_do_not_see_the_flows() -> None:
    r, _, market = eur_release()
    report = report_run(r)
    a, b = (report.traders[t].metrics for t in "ab")
    assert a is not None and b is not None
    # b's returns: the buy costs, the sale costs (before its flow of -15 015), the rise of 53 BBB.
    v = [p.total_value_sek for p in r.trader_equity["b"]]
    assert v[2:] == [D("49950.00"), D("45000.00"), D("29935.00"), D("29935.00"), D("32585.00")]
    chained = v[1] / v[0] * (v[4] + 15015) / v[3] * v[6] / v[5] - 1
    assert abs(b.total_return - chained) < D("1e-25")
    assert b.max_drawdown < D("0.003") and a.max_drawdown < D("0.001")
    # costs: a 13.70 + 10, b 50 + 50; SEK P&L of b is 32 585 - 50 000 + 19 965 = 2550
    assert (a.total_costs_sek, b.total_costs_sek) == (D("23.70"), D("100.00"))
    assert (b.start_value, b.end_value) == (D("50000.00"), D("32585.00"))
    assert b.cost_share is not None and abs(b.cost_share - D(100) / D(2650)) < D("1e-25")
    assert abs(a.total_return + D("13.70") / 54950 + D(10) / D("69951.30")) < D("1e-7")
    pnl = decompose_run(r, entries(record_run(r, IDS)), IDS, market)
    capital = {(x.trader_id, x.session): x.net_capital for x in pnl}
    assert [capital["b", d] for d in DAYS[2:5]] == [50000, 45050, 30035]
    assert {x for (t, _), x in capital.items() if t is None} == {D(100000)}
    with pytest.raises(PnlError, match="2024-01-05 a: net capital"):
        decompose_run(replace(r, transfers=()), entries(record_run(r, IDS)), IDS, market)
    drafts = entries(record_run(replace(r, transfers=()), IDS))
    with pytest.raises(ReconciliationError, match="2024-01-05 a cash SEK"):
        reconcile_run(r, drafts, IDS)


def test_returns_below_100_sek_are_zero_only_with_flows() -> None:
    path = [(D0, D(1000)), (D1, D(1100)), (D2, D(0)), (D3, D(0)), (D4, D(500)), (D5, D(550))]
    flows = {D2: D(-1210), D4: D(500)}
    index = [x for _, x in flow_adjusted(path, flows)]
    assert index == [1000, 1100, 1210, 1210, 1210, 1331]
    assert low_capital_sessions(path, flows) == 0  # no capital at all is not counted
    assert flow_adjusted(path, {}) == path and low_capital_sessions(path, {}) == 0

    def small(left: str) -> tuple[D, int]:
        path = [(D0, D(1000)), (D1, D(left)), (D2, D(left) * 2), (D3, D(300))]
        flows = {D1: D(left) - 1000}
        return flow_adjusted(path, flows)[2][1], low_capital_sessions(path, flows)

    assert small("99.99") == (1000, 1)
    assert small("100.00") == (2000, 0)
    ends_low = [(D0, D(1000)), (D1, D(50))]
    assert low_capital_sessions(ends_low, {D1: D(-950)}) == 0  # no return follows
    tiny = [(D0, D(50)), (D1, D(60))]
    assert flow_adjusted(tiny, {}) == tiny  # constant shares: no rule
    r = run([trader("a", {D0: {}}, "1", ["AAA"])], DAYS, AAA)
    curve = r.trader_equity["a"]
    assert curve_metrics(curve, (), D(100000)) == curve_metrics(curve, (), D(100000), flows={})


def test_report_windows_and_unpaid_releasers() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "100", ("90", "90"), "90", "90", "90"])}
    r = run(
        [
            trader("a", {D0: {"AAA": "0.5"}}, "0.5", ["AAA"], ONCE, {D2: "0"}),
            trader("idle", {D0: {}}, "0.1", ["AAA"]),
            trader("late", {D0: {}}, "0", ["AAA"], changes={D3: "0.0005"}),
            trader("no", {D0: {}}, "0", ["AAA"]),
        ],
        DAYS,
        bars,
    )
    report = report_run(r)
    assert [(t, x.first_session, x.sessions, x.has_flows, x.same_window, x.low_capital_sessions)
            for t, x in report.traders.items()] == [
        ("a", D0, 7, True, True, 0), ("idle", D0, 7, False, True, 0),
        ("late", D3, 4, True, False, 0), ("no", None, 0, False, False, 0),
    ]  # fmt: skip
    assert report.unpaid_releasers == ("a",) and r.dues["a"] > 0


def test_first_funding_from_unallocated_starts_the_index() -> None:
    late = trader("new", {D0: {"AAA": "0.5"}}, "0", ["AAA"], ONCE, {D3: "0.3"})
    r = run([trader("old", {D0: {}}, "0.4", ["AAA"], ONCE), late], DAYS, AAA,
            capital="100000.01")  # fmt: skip
    # floor(0.3 x 100 000.01): funded and decided on the day of the change
    assert moves(r) == [(D3, "new", "30000.00")] and dues(r) == {"new": "0.00"}
    assert calls(late) == [D0, D3] and fills(r, "new") == [(D4, "BUY", 150)]
    m = report_run(r).traders["new"].metrics
    assert m is not None
    assert (m.start_value, m.sessions, m.calendar_days) == (D(30000), 4, 5)
    assert abs(m.total_return + D(10) / 30000) < D("1e-25")
    posted(r, MarketData(AAA, FX))


def test_share_zero_sells_out_and_never_reinvests_what_is_left() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "100", ("110", "110"), "110", "110", "110"])}
    t = trader("a", {D0: {"AAA": "0.5"}, D1: {"AAA": "0.5002"}}, "1", ["AAA"], changes={D2: "0"})
    r = run([t], DAYS, bars)
    # D2: due 99 975. D3: 500 sold at 110: 49 975 + 55 000 - 27.50 = 104 947.50; pays the due.
    assert fills(r, "a") == [(D1, "BUY", 500), (D3, "SELL", 500)]
    assert moves(r) == [(D3, "a", "-99975.00")]
    assert r.trader_equity["a"][-1].cash["SEK"] == D("4972.50")
    assert calls(t) == [D0, D1]  # share 0 is all cash, whatever the strategy says
    fall = {"AAA": series(DAYS, ["100", "100", "100", ("90", "90"), "90", "90", "90"])}
    again = replace(t, strategy=Script({D0: {"AAA": "0.5"}, D1: {"AAA": "0.5002"}}))
    r = run([again], DAYS, fall)
    # the fall is a loss of a: 94 952.50 of 99 975 is paid, the rest stays due
    assert moves(r) == [(D3, "a", "-94952.50")] and dues(r) == {"a": "5022.50"}
    m = report_run(r).traders["a"].metrics
    assert m is not None and m.end_value == 0
    assert abs(m.total_return - (D("94952.50") / 100000 - 1)) < D("1e-25")


def test_release_and_receive_at_one_close_in_trader_id_order() -> None:
    shares = {"a": ("0.5", "0"), "b": ("0.2", "0.6"), "c": ("0.2", "0.3")}
    plans: dict[date, dict[str, str]] = {D0: {}}
    r = run(
        [trader(t, plans, s, ["AAA"], ONCE, {D2: x}) for t, (s, x) in shares.items()], DAYS, AAA
    )
    # The 10 000 unallocated go to b at once; a's 50 000 fill b, then c, one close later.
    assert moves(r) == [
        (D2, "b", "10000.00"),
        (D3, "a", "-50000.00"), (D3, "b", "30000.00"), (D3, "c", "10000.00"),
    ]  # fmt: skip
    assert dues(r) == {"a": "0.00", "b": "0.00", "c": "0.00"}
    posted(r, MarketData(AAA, FX))


def test_what_is_still_due_is_not_budget() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "100", None, None, "100", "100"]),
            "CCC": flat_bars(DAYS, "100")}  # fmt: skip
    plan = {D0: {"AAA": "0.6"}, D1: {"AAA": "0.6002"}, D3: {"AAA": "0.6", "CCC": "0.3"}}
    r = run([trader("a", plan, "1", ["AAA", "CCC"], changes={D2: "0.5"})], DAYS, bars)
    # D2: NAV 99 970, due 49 985. D3 pays the cash of 39 970 and keeps 10 015 due; NAV 60 000, so
    # the budget stays 49 985 and the CCC buy asks for 149 shares, not 180.
    assert moves(r)[0] == (D3, "a", "-39970.00")
    asked = [n.note.quantity for n in r.order_notes if n.note.symbol == "CCC"]
    assert asked and asked[0] == 149


def test_a_new_change_replaces_the_old_due() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "100", None, None, "100", "100"])}
    a = trader("a", {D0: {"AAA": "0.95"}}, "1", ["AAA"], ONCE, {D2: "0.5", D4: "0.8"})
    r = run([a], DAYS, bars)
    # D1: 950 x 100 + 47.50. D2: due 99 952.50 - 49 976.25. D3 pays 4952.50. D4: total 99 952.50,
    # NAV 95 000 less 79 962 is due 15 038. a decides again, which cancels the carried sell, but
    # AAA has no bar on D4 to plan with, so nothing is sold until its next decision.
    assert moves(r) == [(D3, "a", "-4952.50")] and dues(r) == {"a": "15038.00"}
    assert fills(r, "a") == [(D1, "BUY", 950)]


@pytest.mark.parametrize("schedule", [ONCE, Schedule.MONTHLY])
@pytest.mark.parametrize(
    ("prices", "sold"),
    [
        (["100", "100", None, None, "100", "100", "100"], D5),  # no bar on the change day
        (["100", "100", "100", None, None, "100", "100"], D5),  # planned on D2, waits for a bar
        (["100", "100", None, "100", None, "100", "100"], D5),  # planned on D3, waits for a bar
    ],
)
def test_share_zero_is_replanned_until_flat(
    schedule: Schedule, prices: list[str | tuple[str, str] | None], sold: date
) -> None:
    a = trader("a", {D0: {"AAA": "0.95"}}, "1", ["AAA"], schedule, {D2: "0"})
    r = run([a], DAYS, {"AAA": series(DAYS, prices)})
    # D3 pays the cash of 4952.50 and 95 000.00 stays due until the sale of 94 952.50.
    assert fills(r, "a") == [(D1, "BUY", 950), (sold, "SELL", 950)]
    assert moves(r) == [(D3, "a", "-4952.50"), (sold, "a", "-94952.50")]
    assert dues(r) == {"a": "47.50"} and calls(a) == [D0]


def test_share_zero_cancels_the_buys_of_the_change_day() -> None:
    bars = {"AAA": flat_bars(DAYS, "100"),
            "CCC": series(DAYS, ["100", None, None, "100", "100", "100", "100"])}  # fmt: skip
    a = trader("a", {D0: {"AAA": "0.5", "CCC": "0.4"}}, "1", ["AAA", "CCC"], ONCE, {D2: "0"})
    r = run([a], DAYS, bars)
    assert (D2, "CCC", "cancelled_replaced") in [
        (n.note.session, n.note.symbol, n.note.reason.value) for n in r.order_notes
    ]
    assert fills(r, "a") == [(D1, "BUY", 500), (D3, "SELL", 500)]


def test_a_waiting_exit_ends_when_the_share_is_raised_again() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "100", None, None, "100", "100"])}
    a = trader("a", {D0: {"AAA": "0.95"}}, "1", ["AAA"], ONCE, {D2: "0", D4: "0.5"})
    r = run([a], DAYS, bars)
    # D4: a decides for its new share, so the sale of everything is cancelled like any order
    assert fills(r, "a") == [(D1, "BUY", 950)]
    assert r.order_notes[-1].note.reason.value == "cancelled_replaced"


def test_share_zero_retries_a_sale_rule_7_dropped() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "1", "1", "100", "100", "100"])}
    a = trader("a", {D0: {"AAA": "0.2"}}, "1", ["AAA"], ONCE, {D2: "0"})
    r = run([a], DAYS, bars, capital="5000", risk=limits())
    # 10 shares at 1 on D2 and D3 do not pay the commission of 10
    assert fills(r, "a") == [(D1, "BUY", 10), (D5, "SELL", 10)]


@pytest.mark.parametrize(
    ("price", "paid", "left"),
    [  # a: 450 of AAA and 4977.50; due 49 977.50 - 29 986.50 = 19 991.00; 181 then 269 are sold
        ("70", ["-17637.50", "-2353.50"], "0.00"),
        ("10", ["-6777.50", "-2680.00"], "10533.50"),
    ],
)
def test_a_tripped_trader_still_pays_but_never_receives(
    price: str, paid: list[str], left: str
) -> None:
    prices: list[str | tuple[str, str] | None] = ["100", "100", "100", *[price] * 4]
    bars = {"AAA": series(DAYS, prices), "CCC": series(DAYS, prices)}
    a = trader("a", {D0: {"AAA": "0.9"}}, "0.5", ["AAA"], ONCE, {D2: "0.3"})
    b = trader("b", {D0: {"CCC": "0.9"}}, "0.5", ["CCC"], ONCE, {D2: "0.7"})
    r = run([a, b], DAYS, bars, risk=limits(trader_max_drawdown="0.2"))
    # Both trip at D3 while a's sale is under way: a sells on and pays, b's claim is void.
    assert dict(r.trips.traders) == {"a": D3, "b": D3}
    assert moves(r) == [(d, "a", x) for d, x in zip((D3, D4), paid, strict=True)]
    assert dues(r) == {"a": left, "b": "0"} and not r.trader_equity["b"][-1].positions
    posted(r, MarketData(bars, FX))


def test_no_transfers_after_a_system_trip() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "100", "70", "70", "70", "70"])}
    a = trader("a", {D0: {"AAA": "0.9"}}, "0.5", ["AAA"], ONCE, {D2: "0.2", D5: "0.1"})
    b = trader("b", {D0: {"AAA": "0.9"}}, "0.5", ["AAA"], ONCE, {D2: "0.8"})
    r = run([a, b], DAYS, bars, risk=limits(system_max_drawdown="0.15"))
    assert r.trips.system == D3 and not r.transfers
    assert dues(r) == {"a": "29986.50", "b": "-29986.50"}  # as fixed at D2, still open


def test_change_on_the_last_session_leaves_the_dues_open() -> None:
    both = [trader(t, {D0: {"AAA": "0.9"}}, "0.5", ["AAA"], ONCE, {D6: s})
            for t, s in (("a", "0.1"), ("b", "0.9"))]  # fmt: skip
    r = run(both, DAYS, AAA)
    assert not r.transfers and dues(r) == {"a": "39982.00", "b": "-39982.00"}
    assert calls(both[0]) == [D0]  # nothing is decided on the last session


def test_start_between_sessions_uses_the_share_of_the_first_session() -> None:
    r = run([trader("a", {D0: {}}, "0.2", ["AAA"], changes={D0: "0.5"})], DAYS, AAA)
    assert r.start_unallocated_sek == 50000 and not r.transfers and not r.dues


def test_cents_are_conserved() -> None:
    parts = {"a": "0.333333", "b": "0.333333", "c": "0.333333"}
    new = {"a": "0.1", "b": "0.111111", "c": "0.777777"}
    both = [trader(t, {D0: {}}, s, ["AAA"], ONCE, {D2: new[t]}) for t, s in parts.items()]
    r = run(both, DAYS, AAA, capital="1000.07")
    # entitlements 100.00, 111.11 and 777.83, from 333.35 each and 0.02 unallocated
    assert moves(r) == [
        (D2, "c", "0.02"), (D3, "a", "-233.35"), (D3, "b", "-222.24"), (D3, "c", "444.46"),
    ]  # fmt: skip
    cash = [p[-1].cash["SEK"] for p in r.trader_equity.values()]
    left = r.start_unallocated_sek + sum(r.flows("unallocated").values())
    assert cash == [D("100.00"), D("111.11"), D("777.83")] and left == D("11.13")
    assert sum(cash) + left == D("1000.07")


def drawdown(x: Index) -> D:
    assert 0 <= x.nav <= x.peak
    return 1 - x.nav / x.peak  # as rule 3 does


def test_index_is_flow_adjusted() -> None:
    x = Index(D(100))
    x.update(D(90))
    x.rebase(D(30))
    assert (x.nav, x.peak) == (90, 100)  # the flow counts from the next close
    x.update(D(27))
    assert (x.nav, x.peak) == (D("0.81"), 1)
    x.rebase(D(81))  # the peak is 33.3..., then 100 again
    x.update(D(80))
    assert (x.nav, x.peak) == (D("0.8"), 1)
    x.rebase(D(0))
    x.update(D(0))  # no capital: frozen at a drawdown of 20 %
    x.rebase(D(8))
    x.update(D(8))
    assert drawdown(x) == D("0.2")
    x.update(D(20))
    assert drawdown(x) == 0
    x.update(D(15))
    assert drawdown(x) == D("0.25")
    unfunded = Index(D(0))
    unfunded.update(D(0))
    assert (unfunded.nav, unfunded.peak) == (1, 1)
    unfunded.rebase(D(500))
    unfunded.update(D(450))
    assert drawdown(unfunded) == D("0.1")
    lost = Index(D(10))
    lost.update(D(0))
    assert drawdown(lost) == 1
    lost.rebase(D(5))  # only without drawdown limits: starts again
    lost.update(D(4))
    assert drawdown(lost) == D("0.2")


@pytest.mark.parametrize("limit", ["0.1", "0.2", "0.25", "0.3"])
@pytest.mark.parametrize("after", ["0.01", "0.07", "28500", "33333.33", "123456.78"])
def test_a_flow_keeps_the_drawdown_exactly_at_the_limit(limit: str, after: str) -> None:
    x = Index(D(50000))
    x.update(D(50000) * (1 - D(limit)))
    assert drawdown(x) == D(limit)
    for nav in (after, "17.29", "1000.03", after):
        x.rebase(D(nav))
        x.update(D(nav))
        assert drawdown(x) == D(limit)
    x.update(D(after) * 2 / 3)  # a real fall is seen
    assert drawdown(x) > D(limit)


def test_nav_never_exceeds_the_shown_peak() -> None:
    x = Index(D(100))
    x.update(D(90))
    x.rebase(D(30))
    x.update(D("33.33333333333333333333333333"))  # just below the peak of 100 / 3
    assert (x.nav, x.peak) == (1, 1) and drawdown(x) == 0


def test_a_transfer_alone_never_trips_rule_3() -> None:
    bars = {"AAA": series(DAYS, ["100", "100", "90", "90", "90", "90", "90"])}
    plan = {D0: {"AAA": "1"}}
    both = [trader("a", plan, "0.5", ["AAA"], ONCE, {D2: "0.3"}),
            trader("z", {D0: {}}, "0.5", ["AAA"], ONCE)]  # fmt: skip
    r = run(both, DAYS, bars, risk=limits(trader_max_drawdown="0.1"), costs=FREE)
    assert fills(r, "a")[0] == (D1, "BUY", 500)
    assert moves(r) == [(D3, "a", "-16500.00")]  # of 45 000, 184 shares sold
    assert not r.trips.traders


@pytest.mark.parametrize("close, tripped", [("80", False), ("79.99", True)])
def test_a_release_is_no_drawdown(close: str, tripped: bool) -> None:
    """All but 10 % leaves; the limit of 20 % is then reached exactly by the price."""
    bars = {"AAA": series(DAYS, ["100", "100", "100", "100", "100", ("100", close), close])}
    a = trader("a", {D0: {}, D3: {"AAA": "1"}}, "1", ["AAA"], Schedule.DAILY, {D1: "0.1"})
    r = run([a], DAYS, bars, risk=limits(trader_max_drawdown="0.2"), costs=FREE)
    assert moves(r) == [(D2, "a", "-90000.00")]
    assert dict(r.trips.traders) == ({"a": D5} if tripped else {})


def test_broker_id_length_is_checked_before_a_run() -> None:
    # 64 = run id + ":2024-01-02" (11) + ":SEK" (4) + trader (21) + ":withdrawal" (11)
    check_broker_id_length("x" * 17, ["t" * 20], ["A"])
    with pytest.raises(ValueError, match="withdrawal"):
        check_broker_id_length("x" * 18, ["t" * 20], ["A"])


def dated_traders(seed: int) -> list[EngineTrader]:
    """The random traders of `seed` with share changes on two to four sessions."""
    r, base = random.Random(seed), traders(seed)
    changes: dict[str, list[tuple[date, D]]] = {t.trader_id: [] for t in base}
    for day in sorted(r.sample(data(seed)["sessions"][3:], r.randint(2, 4))):
        for t in base:
            share = r.choice([0, 5, 100 // len(base), 100 // len(base)])
            changes[t.trader_id].append((day, D(share) / 100))
    return [replace(t, changes=tuple(changes[t.trader_id])) for t in base]


@cache
def dated(seed: int) -> MultiResult:
    risk = [
        limits(max_order_share="0.5"),
        limits(trader_max_drawdown="0.2", system_max_drawdown="0.3", max_order_share="0.5"),
        limits(trader_max_drawdown="0.1", system_max_drawdown="0.03", max_order_share="0.2",
               max_symbol_capital_share="0.4"),
    ][seed % 3]  # fmt: skip
    with patch.object(multi_engine, "_Run", AuditedRun):
        return run_multi_backtest(
            traders=dated_traders(seed),
            risk_config=risk,
            run_id=f"dated{seed}",
            initial_cash_sek=D(200_000) + D("0.37"),
            **data(seed),
        )


@cache
def replay(seed: int) -> Counter[str]:
    """Derive every transfer from the shares and the equity points (rounded to 0.01)."""
    r, seen = dated(seed), Counter[str]()
    flows = {t: r.flows(t) for t in r.trader_equity}
    due: dict[str, D] = {}
    both = dated_traders(seed)
    applied = {t.trader_id: t.share for t in both}
    pool = r.start_unallocated_sek
    for i, point in enumerate(r.equity_curve):
        day = point.session
        if r.trips.system and day >= r.trips.system:
            assert not any(day in f for f in flows.values())
            seen["system trip after a change"] += bool(due)
            continue
        nav, cash, pay = {}, {}, {}
        for t in both:
            tid, flow = t.trader_id, flows[t.trader_id].get(day, D(0))
            nav[tid] = r.trader_equity[tid][i].total_value_sek - flow
            cash[tid] = r.trader_equity[tid][i].cash["SEK"] - flow
            if (share := t.share_on(day)) != applied[tid]:
                seen["replaced"] += abs(due.get(tid, D(0))) > 1
                applied[tid] = share
                due[tid] = nav[tid] - share * point.total_value_sek
            else:
                pay[tid] = -max(D(0), min(due.get(tid, D(0)), cash[tid]))
                seen["partial release"] += 0 < -pay[tid] < due.get(tid, D(0)) - 1
        today = [f[day] for f in flows.values() if day in f]
        left = pool - sum(x for x in today if x < 0)
        pool -= sum(today)
        assert pool >= 0
        for tid in sorted(due):
            tripped = tid in r.trips.traders and day >= r.trips.traders[tid]
            if tripped and due[tid] < 0:
                due[tid] = D(0)
                seen["claim void"] += 1
            if due[tid] < 0 and left > 0:
                pay[tid] = min(-due[tid], left)
                left -= pay[tid]
                seen["partial funding"] += pay[tid] < -due[tid] - 1
        for tid, actual in ((t, flows[t].get(day, D(0))) for t in flows):
            assert abs(actual - pay.get(tid, D(0))) <= D("0.03"), (day, tid)
            seen["first funding"] += actual > 0 and nav[tid] == 0
            seen["funded with positions"] += actual > 0 and bool(r.trader_equity[tid][i].positions)
            seen["tripped pays"] += actual < 0 and tid in r.trips.traders
            if tid in due:
                due[tid] += actual
            if actual > 0:
                decided = {d.decision.as_of for d in r.decisions if d.trader_id == tid}
                sold_out = not applied[tid]
                assert day in decided or sold_out or i == len(r.equity_curve) - 1
    assert set(due) == set(r.dues)
    assert r.trips.system or all(abs(due[t] - r.dues[t]) <= D("0.05") for t in due)
    return seen


@pytest.mark.parametrize("seed", SEEDS)
def test_random_dated_shares(seed: int) -> None:
    r = dated(seed)
    check_invariants(r)
    replay(seed)
    posted(r, market_of(data(seed)))
    for t, m in report_run(r).traders.items():
        assert (m.metrics is None) == (not any(p.total_value_sek for p in r.trader_equity[t]))


def test_random_runs_exercise_every_case() -> None:
    seen = sum((replay(s) for s in SEEDS), Counter[str]())
    for what in ("replaced", "partial release", "partial funding", "first funding", "claim void",
                 "funded with positions", "tripped pays",
                 "system trip after a change"):  # fmt: skip
        assert seen[what], (what, dict(seen))
