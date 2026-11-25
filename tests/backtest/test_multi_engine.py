"""Hand-checked multi-trader scenarios (costs of `cost_config`: zero slippage)."""

import re
from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import AAA, cost_config, flat_bars, fx_series, weekdays
from multi_helpers import run, series, trader

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.engine import NoteReason, Schedule
from tradingbot.backtest.multi_books import Books
from tradingbot.backtest.multi_fills import unfilled_notes
from tradingbot.backtest.multi_traders import engine_trader
from tradingbot.backtest.multi_types import FundedBuys, MultiResult
from tradingbot.backtest.sim_broker import SimBroker
from tradingbot.coordinator import Funding, TraderOrder, net_orders
from tradingbot.domain.side import Side
from tradingbot.traders.config import TraderConfig

DAYS = weekdays(date(2024, 1, 2), date(2024, 1, 12))  # Tue 2 Jan .. Fri 12 Jan
D0, D1, D2, D3, D4 = DAYS[:5]


def fills(r: MultiResult) -> list[tuple[date, str, str, int]]:
    return [(f.session, f.symbol, f.side.value, int(f.quantity)) for f in r.fills]


def notes(r: MultiResult) -> list[tuple[date, str, str, int, int, str]]:
    return [
        (n.note.session, n.trader_id, n.note.symbol, int(n.note.quantity), int(n.filled),
         n.note.reason.value)
        for n in r.order_notes
    ]  # fmt: skip


def parts(r: MultiResult, day: date) -> list[tuple[str, str, str, int, D, D]]:
    return [
        (f.symbol, f.kind, f.part.trader_id, int(f.part.quantity), f.part.sek, f.part.commission)
        for f in r.trader_fills
        if f.session == day
    ]


def sek(r: MultiResult, tid: str, day: date) -> D:
    return next(p.cash["SEK"] for p in r.trader_equity[tid] if p.session == day)


def test_crossing_eur_and_reduction() -> None:
    days = DAYS[:3]
    r = run(
        [
            trader("a", {D0: {"AAA": "0.8"}, D1: {"AAA": "0.4"}}, "0.5", ["AAA"]),
            trader("b", {D0: {"BBB": "0.5"}, D1: {"AAA": "0.5", "BBB": "0.5"}}, "0.3",
                   ["AAA", "BBB"]),
        ],
        days,
        {"AAA": series(days, ["100", "100", "110"]), "BBB": flat_bars(days, "50")},
        capital="100000.01",
    )  # fmt: skip
    # Start: a 50 000.005 and b 30 000.003 floored to cents; the rest is unallocated.
    assert (sek(r, "a", D0), sek(r, "b", D0)) == (D("50000.00"), D("30000.00"))
    assert r.start_unallocated_sek == D("20000.01")
    # Jan 3: a buys 0.8 * 50 000 / 100 = 400 AAA: 40 000 + 20 -> cash 9980.
    #   b buys 0.5 * 30 000 / 500 = 30 BBB: 1503 EUR = 15 030 + fee 20 -> cash 14 950.
    assert (sek(r, "a", D1), sek(r, "b", D1)) == (D("9980.00"), D("14950.00"))
    # Decision Jan 3: NAV a 49 980 -> AAA 199 (-201); NAV b 29 950 -> AAA 149 (+149), BBB 29 (-1).
    # Jan 4: BBB sale pays 495 - 20 = 475, so b has 15 425 for AAA at 110:
    #   140 * 110 + 10 + 1.00 reserve = 15 411 fits, 141 does not -> b buys 140.
    #   The market sale stays 52 (201 - 149), so a sells 140 + 52 = 192.
    assert fills(r) == [
        (D1, "AAA", "BUY", 400), (D1, "BBB", "BUY", 30),
        (D2, "AAA", "SELL", 52), (D2, "BBB", "SELL", 1),
    ]  # fmt: skip
    assert notes(r) == [
        (D2, "a", "AAA", 201, 192, "reduced_counterparty"),
        (D2, "b", "AAA", 149, 140, "reduced_for_cash"),
    ]
    assert parts(r, D2) == [
        ("AAA", "market", "a", 52, D("5710.00"), D("10.00")),
        ("BBB", "market", "b", 1, D("495.00"), D("0.50")),
        ("AAA", "internal", "b", 140, D("15400.00"), D("0.00")),
        ("AAA", "internal", "a", 140, D("15400.00"), D("0.00")),
    ]
    # a: 9980 + 5710 + 15 400; b: 14 950 + 475 - 15 400.
    assert (sek(r, "a", D2), sek(r, "b", D2)) == (D("31090.00"), D("25.00"))
    end = {t: p[-1] for t, p in r.trader_equity.items()}
    assert dict(end["a"].positions) == {"AAA": D(208)}
    assert dict(end["b"].positions) == {"AAA": D(140), "BBB": D(29)}
    # a 208 * 110 + 31 090 = 53 970; b 140 * 110 + 29 * 500 + 25 = 29 925.
    assert (end["a"].total_value_sek, end["b"].total_value_sek) == (D("53970.00"), D("29925.00"))
    assert r.equity_curve[-1].total_value_sek == D("53970.00") + D("29925.00") + D("20000.01")
    # Requested buys at the open: b 30 * 500 on Jan 3, 149 * 110 on Jan 4 (140 funded).
    assert dict(r.funding) == {
        "a": FundedBuys(D(40000), D(40000)),
        "b": FundedBuys(D(15000 + 16390), D(15000 + 15400)),
    }
    assert [(x.run_key, x.stage) for x in r.risk_runs] == [
        ("r:2024-01-02", "targets"), ("r:2024-01-02", "orders"),
        ("r:2024-01-03", "targets"), ("r:2024-01-03", "orders"),
        ("r:2024-01-04", "targets"),
    ]  # fmt: skip


def test_eur_cross_uses_the_fill_day_fixing() -> None:
    days = DAYS[:3]
    r = run(
        [
            trader("a", {D0: {"BBB": "0.6"}, D1: {"BBB": "0.2"}}, "0.5", ["BBB"]),
            trader("b", {D0: {}, D1: {"BBB": "0.5"}}, "0.5", ["BBB"]),
        ],
        days,
        {"BBB": flat_bars(days, "50")},
        fx=[*fx_series(days[:2], "10"), *fx_series(days[2:], "10.5")],
    )
    # Jan 3: a buys 60: 3003 EUR = 30 030 + 20. Decision Jan 3: a 19 (-41), b 50 (+50).
    # Jan 4 at 10.5: market buy 9 = 450 + 3 EUR = 4756.50 + 20; cross 41 * 50 * 10.5 = 21 525.
    assert fills(r) == [(D1, "BBB", "BUY", 60), (D2, "BBB", "BUY", 9)]
    assert parts(r, D2) == [
        ("BBB", "market", "b", 9, D("4756.50"), D("3.00")),
        ("BBB", "internal", "b", 41, D("21525.00"), D("0.00")),
        ("BBB", "internal", "a", 41, D("21525.00"), D("0.00")),
    ]
    assert (sek(r, "a", D2), sek(r, "b", D2)) == (D("41475.00"), D("23698.50"))
    last = r.trader_fills[-1]
    assert (last.price, last.fx_rate_sek, last.currency) == (D(50), D("10.5"), "EUR")
    assert last.broker_id(r.run_id) == "r:2024-01-04:BBB:a:internal"


def test_different_schedules_carry_pending_orders() -> None:
    days = DAYS[:5]
    r = run(
        [
            trader("w", {D0: {"CCC": "0.5"}}, "0.5", ["CCC"], Schedule.ONCE),
            trader("d", {D0: {"AAA": "0.5"}, D1: {"AAA": "0.2"}, D2: {"AAA": "0.2"}}, "0.5",
                   ["AAA"]),
        ],
        days,
        {
            "AAA": flat_bars(days, "100"),
            "CCC": series(days, ["100", None, None, "50", "50"]),
        },
        actions={"CCC": CorporateActions(splits=(Split("CCC", D3, D(2)),))},
    )  # fmt: skip
    # w's buy of 250 CCC waits two sessions for a bar, through d's decisions, and is
    # doubled by the split; d's own orders trade every day.
    assert [f for f in fills(r) if f[1] == "CCC"] == [(D3, "CCC", "BUY", 500)]
    assert [n for n in notes(r) if n[1] == "w"] == [(D1, "w", "CCC", 250, 0, "deferred_no_bar")]
    assert [f[:3] for f in fills(r) if f[1] == "AAA"][:2] == [
        (D1, "AAA", "BUY"), (D2, "AAA", "SELL"),
    ]  # fmt: skip


def test_decider_replaces_its_pending_and_the_last_session_leaves_it_unfilled() -> None:
    days = DAYS[:3]
    r = run(
        [trader("d", {D0: {"CCC": "0.5"}}, "1", ["CCC"]),
         trader("w", {D0: {"CCC": "0.5"}}, "0", ["CCC"], Schedule.ONCE)],
        days,
        {"CCC": series(days, ["100", None, None])},
    )  # fmt: skip
    assert notes(r) == [
        (D1, "d", "CCC", 500, 0, "deferred_no_bar"),
        (D1, "d", "CCC", 500, 0, "cancelled_replaced"),
    ]
    r = run(
        [trader("w", {D0: {"CCC": "0.5"}}, "1", ["CCC"], Schedule.ONCE)],
        days[:2],
        {"CCC": series(days[:2], ["100", None])},
    )
    assert notes(r) == [(D1, "w", "CCC", 500, 0, "unfilled_at_end")]


def test_dividend_and_split_per_trader() -> None:
    days = DAYS[:4]
    r = run(
        [
            trader("a", {D0: {"AAA": "0.04", "BBB": "0.03"}}, "0.25", ["AAA", "BBB"],
                   Schedule.ONCE),
            trader("b", {D0: {"AAA": "0.04"}}, "0.5", ["AAA"], Schedule.ONCE),
        ],
        days,
        {"AAA": series(days, ["200", "200", "200", "100"]), "BBB": flat_bars(days, "50")},
        actions={
            "AAA": CorporateActions((Dividend("AAA", D2, D("0.0833")),),
                                    (Split("AAA", D3, D("1.5")),)),
            "BBB": CorporateActions((Dividend("BBB", D2, D("0.50")),)),
        },
    )  # fmt: skip
    # a holds 5 AAA and 1 BBB, b 10 AAA. 15 * 0.0833 = 1.2495 -> 1.25: a 0.41(6), b 0.83(3);
    # floors 41 + 83, the cent goes to the larger remainder (a).
    got = [
        (t.trader_id, e.symbol, e.kind.value, e.amount, int(e.quantity_after))
        for t in r.cash_events
        for e in [t.event]
    ]
    assert got == [
        ("a", "AAA", "dividend", D("0.42"), 5),
        ("b", "AAA", "dividend", D("0.83"), 10),
        ("a", "BBB", "dividend", D("0.50"), 1),
        # 5 -> 7.5: half a share at 200 / 1.5 = 66.67; 10 -> 15.
        ("a", "AAA", "split", D("66.67"), 7),
        ("b", "AAA", "split", D("0.00"), 15),
    ]
    assert [e.ratio for e in r.cash_events] == [None, None, None, (3, 2), (3, 2)]
    # The EUR dividend stays in EUR and counts in the NAV.
    end = r.trader_equity["a"][-1]
    assert end.cash["EUR"] == D("0.50")
    assert end.total_value_sek == end.cash["SEK"] + 700 + 500 + 5


def test_dividend_part_of_zero_cents_is_skipped() -> None:
    days = DAYS[:3]
    r = run(
        [trader(t, {D0: {"AAA": w}}, "0.5", ["AAA"], Schedule.ONCE)
         for t, w in (("a", "0.002"), ("b", "0.8"))],
        days,
        {"AAA": flat_bars(days, "100")},
        actions={"AAA": CorporateActions((Dividend("AAA", D2, D("0.0001")),))},
    )  # fmt: skip
    # 401 * 0.0001 = 0.04: a holds 1 of 401 shares and gets 0.00.
    assert [(e.trader_id, e.event.amount) for e in r.cash_events] == [("b", D("0.04"))]


def test_split_ratio_the_ledger_cannot_hold_raises() -> None:
    days = DAYS[:3]
    actions = {"AAA": CorporateActions(splits=(Split("AAA", D2, D(1) / 3),))}
    bars = {"AAA": series(days, ["100", "100", "300"])}
    with pytest.raises(ValueError, match="not representable"):
        run([trader("a", {D0: {"AAA": "1"}}, "1", ["AAA"])], days, bars, actions=actions)
    run([trader("a", {D0: {}}, "1", ["AAA"])], days, bars, actions=actions)  # nobody holds it


def test_split_of_ratio_one_raises() -> None:
    days = DAYS[:3]
    actions = {"AAA": CorporateActions(splits=(Split("AAA", D2, D("1.0")),))}
    with pytest.raises(ValueError, match="split AAA 2024-01-04: ratio 1 is not a split"):
        run([trader("a", {D0: {"AAA": "1"}}, "1", ["AAA"])], days,
            {"AAA": flat_bars(days, "100")}, actions=actions)  # fmt: skip


# c buys 2 (fully crossed, no market order) or 3 (1 share approved, worth half a share later).
@pytest.mark.parametrize("weight", ["0.004", "0.006"])
def test_split_rounding_never_creates_an_unapproved_market_order(weight: str) -> None:
    days = DAYS[:4]
    r = run(
        [
            trader("a", {D0: {"AAA": "0.15"}, D1: {}}, "0.01", ["AAA"]),
            trader("b", {D0: {"AAA": "0.15"}, D1: {}}, "0.01", ["AAA"]),
            trader("c", {D0: {}, D1: {"AAA": weight}}, "0.5", ["AAA"], Schedule.DAILY),
        ],
        days[:3],
        {"AAA": series(days[:3], ["100", "100", "200"])},
        actions={"AAA": CorporateActions(splits=(Split("AAA", D2, D("0.5")),))},
    )
    # After the 1:2 split a's and b's sells vanish and c's remaining share is more than the
    # approved market order.
    assert fills(r) == [(D1, "AAA", "BUY", 2)]
    assert notes(r) == [
        (D2, "a", "AAA", 1, 0, "dropped_after_split"),
        (D2, "b", "AAA", 1, 0, "dropped_after_split"),
        (D2, "c", "AAA", 1, 0, "dropped_after_split"),
    ]
    assert [e.event.amount for e in r.cash_events] == [D("100.00"), D("100.00")]
    assert r.funding["c"] == FundedBuys(D(200), D(0))  # 1 share at 200, a shortfall


def test_no_proceeds_sale_at_the_open_is_an_alert_note() -> None:
    days = DAYS[:3]
    r = run(
        [trader("a", {D0: {"BBB": "0.01"}, D1: {}}, "1", ["BBB"])],
        days,
        {"BBB": series(days, ["50", "50", "0.50"])},
    )
    # 2 shares at 0.50 EUR are worth 10 SEK, less than the 20 SEK fee.
    assert fills(r) == [(D1, "BBB", "BUY", 2)]
    assert notes(r) == [(D2, "a", "BBB", 2, 0, "no_proceeds_alert")]


def test_notes_of_blocked_and_dropped_orders_without_a_bar() -> None:
    # Rule 6 cannot block in this engine (books never go short), so the notes are tested alone.
    orders = [TraderOrder("a", s, D(q)) for s, q in (("AAA", 5), ("BBB", -3), ("CCC", 2))]
    funding = Funding(net_orders([]), ("BBB", "CCC"), (), (), ())
    got = unfilled_notes(
        D1,
        orders,
        funding,
        blocked=frozenset({"AAA"}),
        no_bar=frozenset({"AAA", "BBB", "CCC"}),
        dropped_by_risk=frozenset({"BBB"}),
    )
    assert [(n.note.symbol, n.note.side, int(n.note.quantity), n.note.reason) for n in got] == [
        ("AAA", Side.BUY, 5, NoteReason.BLOCKED_BY_RISK),
        ("BBB", Side.SELL, 3, NoteReason.DROPPED_BY_RISK),
        ("CCC", Side.BUY, 2, NoteReason.DROPPED_AFTER_SPLIT),
    ]


def test_bad_inputs() -> None:
    bars = {"AAA": flat_bars(DAYS, "100")}
    a, b = (trader(t, {D0: {}}, "0.6", ["AAA"]) for t in "ab")
    with pytest.raises(ValueError, match="more than 1"):
        run([a, b], DAYS, bars)
    with pytest.raises(ValueError, match="unique"):
        run([a, a], DAYS, bars)
    with pytest.raises(ValueError, match="unique"):
        run([], DAYS, bars)
    with pytest.raises(ValueError, match="unknown symbols"):
        run([trader("a", {D0: {}}, "1", ["ZZZ"])], DAYS, bars)
    with pytest.raises(ValueError, match="cents"):
        run([a], DAYS, bars, capital="100.001")
    with pytest.raises(ValueError, match="trader id"):
        trader("unallocated", {}, "1", ["AAA"])
    with pytest.raises(ValueError, match="share"):
        trader("a", {}, "1.1", ["AAA"])
    with pytest.raises(ValueError, match="share"):
        trader("a", {}, "1", ["AAA"], changes={D1: "-0.1"})
    with pytest.raises(ValueError, match="ascending"):
        trader("a", {}, "1", ["AAA"], changes={D2: "0.1", D1: "0.2"})
    late = trader("c", {D0: {}}, "0.4", ["AAA"], changes={D2: "0.5"})
    message = "r: shares sum to more than 1 on 2024-01-04: 1.1 (a 0.6, c 0.5)"
    with pytest.raises(ValueError, match=re.escape(message)):
        run([a, late], DAYS, bars)


def test_engine_trader_takes_the_share_changes_of_the_window() -> None:
    def config(*shares: tuple[date, str]) -> TraderConfig:
        return TraderConfig.model_validate(
            {
                "id": "a", "strategy": "buy_and_hold", "universe": ["AAA"], "schedule": "weekly",
                "allocations": [{"from": d, "budget_share": D(s)} for d, s in shares],
                "approval": "auto", "account": "x", "enabled": True,
            }
        )  # fmt: skip

    same = config((D0, "0.5"), (D2, "0.2"), (D4, "0.6"))
    t = engine_trader(same, D1, D3)
    assert (t.trader_id, t.share, t.schedule, t.symbols) == (
        "a", D("0.5"), Schedule.WEEKLY, ("AAA",),
    )  # fmt: skip
    assert t.changes == ((D2, D("0.2")),)
    assert [t.share_on(d) for d in (D1, D2, D3)] == [D("0.5"), D("0.2"), D("0.2")]
    assert engine_trader(same, D2, D4).changes == ((D4, D("0.6")),)
    with pytest.raises(ValueError, match="a: trader is disabled"):
        engine_trader(same.model_copy(update={"enabled": False}), D0, D3)


@pytest.mark.parametrize("what", ["cash", "position", "negative"])
def test_reconcile_raises_on_any_difference(what: str) -> None:
    traders = [trader(t, {D0: {}}, "0.5", ["AAA"]) for t in "ab"]
    books = Books(traders, D(1000), {"AAA": AAA})
    broker = SimBroker({"AAA": AAA}, cost_config(), D(1000))
    books.reconcile("r:day", broker)
    if what == "cash":
        books.by_trader["a"].credit("SEK", D("0.01"))
    elif what == "position":
        books.by_trader["a"].set_position("AAA", D(1))
    else:  # the sum still matches
        books.by_trader["a"].credit("SEK", D("-500.01"))
        books.by_trader["b"].credit("SEK", D("500.01"))
    with pytest.raises(
        RuntimeError,
        match="r:day: negative SEK cash of a" if what == "negative" else "r:day: .*books",
    ):
        books.reconcile("r:day", broker)
