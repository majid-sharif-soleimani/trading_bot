from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import AAA, BBB, bar, cost_config, fx_series, weekdays

from tradingbot.backtest.corporate_actions import CorporateActions, Split
from tradingbot.backtest.engine import (
    BacktestResult,
    NoteReason,
    Schedule,
    decision_sessions,
    run_backtest,
)
from tradingbot.backtest.fx import FxTable
from tradingbot.domain.market import Bar, FxRate, Instrument
from tradingbot.domain.side import Side
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio

DAYS = weekdays(date(2024, 1, 29), date(2024, 2, 9))  # Mon Jan 29 .. Fri Feb 9


class Fixed:
    name = "fixed"
    version = "1"

    def __init__(self, weights: dict[str, D]) -> None:
        self.weights = weights

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        return TargetPortfolio(self.weights)


def run(
    weights: dict[str, D],
    bars: dict[str, list[Bar]],
    schedule: Schedule = Schedule.DAILY,
    instruments: list[Instrument] | None = None,
    fx: list[FxRate] | None = None,
    cash: str = "100000",
) -> BacktestResult:
    return run_backtest(
        strategy=Fixed(weights),
        instruments=instruments or [AAA, BBB],
        bars=bars,
        fx_rates=fx if fx is not None else fx_series(DAYS, "10"),
        sessions=DAYS,
        start=DAYS[0],
        end=DAYS[-1],
        schedule=schedule,
        initial_cash_sek=D(cash),
        cost_config=cost_config(),
    )


def flat(price: str, skip: set[date] | None = None) -> list[Bar]:
    return [bar(d, price) for d in DAYS if d not in (skip or set())]


def test_schedules() -> None:
    first, last = DAYS[0], DAYS[-1]
    assert decision_sessions(DAYS, Schedule.ONCE) == {first}
    assert decision_sessions(DAYS, Schedule.DAILY) == set(DAYS[:-1])
    # ISO weeks: Jan 29-Feb 2 and Feb 5-9; last session is never a decision day.
    assert decision_sessions(DAYS, Schedule.WEEKLY) == {first, date(2024, 2, 2)}
    assert decision_sessions(DAYS, Schedule.MONTHLY) == {first, date(2024, 1, 31)}
    assert last not in decision_sessions(DAYS, Schedule.DAILY)
    assert decision_sessions([], Schedule.DAILY) == frozenset()


def test_once_trades_only_on_first_decision() -> None:
    r = run({"AAA": D("0.5")}, {"AAA": flat("100")}, Schedule.ONCE, [AAA])
    assert [d.as_of for d in r.decisions] == [DAYS[0]]
    assert [(f.session, f.quantity) for f in r.fills] == [(DAYS[1], D(500))]


def test_stale_bar_on_decision_day_means_no_order() -> None:
    # AAA has no bar on the month-end decision session: no order despite a 50 % target.
    bars = {"AAA": flat("100", skip={DAYS[0], DAYS[2]})}
    r = run({"AAA": D("0.5")}, bars, Schedule.MONTHLY, [AAA])
    assert [d.as_of for d in r.decisions] == [DAYS[0], DAYS[2]]
    assert r.fills == ()


def test_missing_bar_defers_then_new_decision_cancels() -> None:
    # Daily schedule: the Jan 30 order for BBB finds no bar on Jan 31 and is deferred,
    # then the Jan 31 decision replaces it.
    bars = {"AAA": flat("100"), "BBB": flat("50", skip={date(2024, 1, 31)})}
    r = run({"BBB": D("0.5")}, bars, instruments=[AAA, BBB])
    reasons = [(n.session, n.reason) for n in r.order_notes]
    assert (date(2024, 1, 31), NoteReason.DEFERRED_NO_BAR) in reasons
    assert (date(2024, 1, 31), NoteReason.CANCELLED_REPLACED) in reasons
    assert all(f.session != date(2024, 1, 31) for f in r.fills)


def test_cash_never_negative() -> None:
    r = run({"AAA": D("1"), "BBB": D("0")}, {"AAA": flat("100"), "BBB": flat("50")}, cash="1000")
    for p in r.equity_curve:
        assert all(v >= 0 for v in p.cash.values())
    assert r.fills[0].quantity == D(9)  # 9 * 100 + commission 10.00 = 910.00 <= 1000


def test_fx_decision_cannot_see_fill_day_but_fill_uses_it() -> None:
    d0, d1 = DAYS[0], DAYS[1]
    fx = fx_series([d0], "10") + fx_series(DAYS[1:], "11")
    r = run({"BBB": D("0.5")}, {"AAA": flat("100"), "BBB": flat("50")}, Schedule.ONCE, fx=fx)
    (fill,) = r.fills
    assert fill.session == d1
    # Sized at 10: floor(50 000 / (50 * 10)) = 100 (at 11 it would be 90).
    assert fill.quantity == D(100)
    # Filled at 11: (5000 + 3.00) * 11 = 55 033.00 SEK.
    assert fill.costs.sek_equiv == D("55033.00")
    with pytest.raises(ValueError):
        FxTable(fx).view(d0).rate_on("USD", d0)
    assert FxTable(fx).view(d0).rate_on("EUR", d1).fixing_day == d0


def test_stale_fx_beyond_seven_days_raises() -> None:
    fx = fx_series([DAYS[0]], "10")
    with pytest.raises(ValueError, match="stale"):
        run({"BBB": D("0.5")}, {"AAA": flat("100"), "BBB": flat("50")}, fx=fx)


def test_sell_then_buy_ordering_and_side() -> None:
    bars = {"AAA": flat("100"), "BBB": flat("50")}
    r = run({"AAA": D("0.9")}, bars, Schedule.ONCE)
    assert [f.side for f in r.fills] == [Side.BUY]


def test_deferral_noted_once_and_unfilled_at_end() -> None:
    bars = {"AAA": flat("100"), "BBB": flat("50", skip=set(DAYS[1:]))}
    r = run({"BBB": D("0.5")}, bars, Schedule.ONCE)
    assert [(n.session, n.reason) for n in r.order_notes] == [
        (DAYS[1], NoteReason.DEFERRED_NO_BAR),
        (DAYS[-1], NoteReason.UNFILLED_AT_END),
    ]


def test_bad_sessions_and_range() -> None:
    with pytest.raises(ValueError, match="start"):
        run_backtest(
            strategy=Fixed({}),
            instruments=[AAA],
            bars={"AAA": flat("100")},
            fx_rates=[],
            sessions=DAYS,
            start=DAYS[-1],
            end=DAYS[0],
            schedule=Schedule.ONCE,
            initial_cash_sek=D(1000),
            cost_config=cost_config(),
        )
    with pytest.raises(ValueError, match="ascending"):
        run_backtest(
            strategy=Fixed({}),
            instruments=[AAA],
            bars={"AAA": flat("100")},
            fx_rates=[],
            sessions=[DAYS[1], DAYS[0]],
            start=DAYS[0],
            end=DAYS[-1],
            schedule=Schedule.ONCE,
            initial_cash_sek=D(1000),
            cost_config=cost_config(),
        )


class Switch:
    """Buys 50 % on the first decision, then goes flat (decision on the day before the split)."""

    name = "switch"
    version = "1"

    def __init__(self, flat_from: date) -> None:
        self.flat_from = flat_from

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        w = D(0) if as_of >= self.flat_from else D("0.5")
        return TargetPortfolio({"AAA": w})


def _split_run(strategy: Fixed | Switch, schedule: Schedule) -> BacktestResult:
    split_day = DAYS[2]
    bars = [bar(d, "100") if d < split_day else bar(d, "50") for d in DAYS]
    return run_backtest(
        strategy=strategy,
        instruments=[AAA],
        bars={"AAA": bars},
        fx_rates=[],
        sessions=DAYS,
        start=DAYS[0],
        end=DAYS[-1],
        schedule=schedule,
        initial_cash_sek=D(100000),
        cost_config=cost_config(),
        corporate_actions={"AAA": CorporateActions(splits=(Split("AAA", split_day, D(2)),))},
    )


def test_pending_sell_is_rescaled_across_split() -> None:
    # Buy 500 @ 100 on day 1; the day-1 decision (flat) sells 500 pre-split shares, which
    # fill on the split day (2:1) as 1000 post-split shares: a full exit.
    r = _split_run(Switch(DAYS[1]), Schedule.DAILY)
    sells = [f for f in r.fills if f.side is Side.SELL]
    assert sells[0].quantity == D(1000)
    assert r.equity_curve[3].positions == {}


def test_pending_buy_is_rescaled_across_split() -> None:
    # Split between decision (day 1) and fill (day 2). Exposure is kept in post-split terms.
    r = _split_run(Fixed({"AAA": D("0.5")}), Schedule.DAILY)
    # Day 1 decision: V = ~99 987.5, target floor(0.5 V / 100) = 499 vs 500 held -> sell 1,
    # filled on the split day as 2 post-split shares; position 1000 - 2 = 998.
    assert r.fills[1].quantity == D(2)
    assert r.equity_curve[2].positions == {"AAA": D(998)}
