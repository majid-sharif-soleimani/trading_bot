"""Hand-checked 3-month scenario: monthly schedule, SEK stock AAA and EUR stock BBB.

Setup (zero slippage; commission 0.05 % with minimum 10 SEK / 3 EUR, EUR cap 1 %;
FX fee max(0.002 % of SEK amount, 20 SEK)); sessions are all weekdays
2024-01-02..2024-03-28. Initial cash 100 000 SEK.
Raw prices: open = level(month) every day; close = level except on the last session of a
month, where it equals the next month's level.
  AAA (SEK):  Jan 100, Feb 110, Mar 120, (Apr 130 -> Mar 28 close)
  BBB (EUR):  Jan 50,  Feb 55,  Mar 60,  (Apr 65 -> Mar 28 close)
  EUR/SEK:    Jan 10,  Feb 11,  Mar 12; no fixing on 2024-03-01 (fallback to Feb 29 = 11)
BBB has no bar on 2024-02-01. AAA pays 2.00 SEK on ex-date 2024-02-15.
Toy strategy: weights AAA 0.4 / BBB 0.5 until the Jan 31 decision, then 0.2 / 0.8.
"""

from datetime import date
from decimal import Decimal as D

from engine_helpers import AAA, BBB, bar, cost_config, fx_series, weekdays

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend
from tradingbot.backtest.costs import Side
from tradingbot.backtest.engine import BacktestResult, Schedule, run_backtest
from tradingbot.domain.market import Bar
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio

SESSIONS = weekdays(date(2024, 1, 2), date(2024, 3, 28))
MONTH_END = {date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 28)}
AAA_LEVEL = {1: "100", 2: "110", 3: "120", 4: "130"}
BBB_LEVEL = {1: "50", 2: "55", 3: "60", 4: "65"}
FX_LEVEL = {1: "10", 2: "11", 3: "12"}


def _bars(levels: dict[int, str], skip: date | None = None) -> list[Bar]:
    out = []
    for d in SESSIONS:
        if d == skip:
            continue
        close = levels[d.month + 1] if d in MONTH_END else levels[d.month]
        out.append(bar(d, levels[d.month], close))
    return out


class ToyStrategy:
    name = "toy"
    version = "1"

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        assert as_of == market.as_of
        if as_of >= date(2024, 1, 31):
            return TargetPortfolio({"AAA": D("0.2"), "BBB": D("0.8")})
        return TargetPortfolio({"AAA": D("0.4"), "BBB": D("0.5")})


def run() -> BacktestResult:
    fx = []
    for d in SESSIONS:
        if d != date(2024, 3, 1):
            fx += fx_series([d], FX_LEVEL[d.month])
    return run_backtest(
        strategy=ToyStrategy(),
        instruments=[AAA, BBB],
        bars={"AAA": _bars(AAA_LEVEL), "BBB": _bars(BBB_LEVEL, skip=date(2024, 2, 1))},
        fx_rates=fx,
        sessions=SESSIONS,
        start=SESSIONS[0],
        end=SESSIONS[-1],
        schedule=Schedule.MONTHLY,
        initial_cash_sek=D("100000"),
        cost_config=cost_config(),
        corporate_actions={
            "AAA": CorporateActions(dividends=(Dividend("AAA", date(2024, 2, 15), D("2.00")),))
        },
        data_snapshot="synthetic-scenario",
    )


def test_decision_and_fill_sessions() -> None:
    r = run()
    assert [d.as_of for d in r.decisions] == [
        date(2024, 1, 2),
        date(2024, 1, 31),
        date(2024, 2, 29),
    ]
    assert r.data_snapshot == "synthetic-scenario"


def test_fills_exact() -> None:
    r = run()
    got = [
        (
            f.session,
            f.symbol,
            f.side,
            f.quantity,
            f.costs.fill_price,
            f.costs.notional,
            f.costs.commission,
            f.costs.fx_fee,
            dict(f.costs.net_cash),
        )
        for f in r.fills
    ]
    assert got == [
        # Decision 2024-01-02: V = 100 000. AAA 0.4 -> 40 000 / 100 = 400.
        # BBB 0.5 -> 50 000 / (50 EUR * 10) = 100.
        # Jan 3 AAA buy 400 @ 100: notional 40 000.00, commission max(20.00, 10) = 20.00,
        #   net SEK -40 020.00.
        (date(2024, 1, 3), "AAA", Side.BUY, D(400), D(100), D("40000.00"), D("20.00"),
         D("0.00"), {"SEK": D("-40020.00")}),
        # Jan 3 BBB buy 100 @ 50 EUR: notional 5000.00, commission max(2.50, 3.00) = 3.00,
        #   converted 5003.00 EUR * 10 = 50 030.00 SEK, fee max(1.0006, 20) = 20.00,
        #   net SEK -50 050.00, EUR 0.00.
        (date(2024, 1, 3), "BBB", Side.BUY, D(100), D(50), D("5000.00"), D("3.00"),
         D("20.00"), {"EUR": D("0.00"), "SEK": D("-50050.00")}),
        # Decision 2024-01-31 (V = 108 930.00, see equity test; FX 10, not Feb's 11):
        #   AAA 0.2 * 108 930 / 110 = 198.05 -> 198 (sell 202);
        #   BBB 0.8 * 108 930 / (55 * 10) = 158.44 -> 158 (buy 58).
        # Feb 1 AAA sell 202 @ 110: notional 22 220.00, commission 11.11 (11.110),
        #   net SEK +22 208.89. BBB has no bar on Feb 1 -> deferred.
        (date(2024, 2, 1), "AAA", Side.SELL, D(202), D(110), D("22220.00"), D("11.11"),
         D("0.00"), {"SEK": D("22208.89")}),
        # Feb 2 BBB buy @ 55 EUR, FX 11. Cash 32 138.89 cannot pay 58 shares:
        #   cost(q) = (55 q + 3) * 11 + 20 <= 32 138.89 -> q <= 53.03 -> 53.
        #   53 * 55 = 2915.00, commission max(1.4575, 3.00) = 3.00, converted 2918.00 EUR
        #   * 11 = 32 098.00 SEK, fee 20.00, net SEK -32 118.00 (58 would need 35 143.00).
        (date(2024, 2, 2), "BBB", Side.BUY, D(53), D(55), D("2915.00"), D("3.00"),
         D("20.00"), {"EUR": D("0.00"), "SEK": D("-32118.00")}),
        # Decision 2024-02-29 (V = 125 156.89): AAA 0.2 * V / 120 = 208.59 -> 208 (buy 10);
        #   BBB 0.8 * V / (60 * 11) = 151.70 -> 151 (sell 2). Sells first.
        # Mar 1 BBB sell 2 @ 60 EUR: notional 120.00; commission min 3.00 but the 1 % cap
        #   (1.20) overrides it -> 1.20; converted 118.80 EUR; no fixing on Mar 1, so
        #   Feb 29's 11: 1306.80 SEK, fee 20.00, net SEK +1286.80.
        (date(2024, 3, 1), "BBB", Side.SELL, D(2), D(60), D("120.00"), D("1.20"),
         D("20.00"), {"EUR": D("0.00"), "SEK": D("1286.80")}),
        # Mar 1 AAA buy 10 @ 120: notional 1200.00, commission max(0.60, 10) = 10.00,
        #   net SEK -1210.00 (affordable only because the sell came first).
        (date(2024, 3, 1), "AAA", Side.BUY, D(10), D(120), D("1200.00"), D("10.00"),
         D("0.00"), {"SEK": D("-1210.00")}),
    ]  # fmt: skip


def test_notes_and_events() -> None:
    r = run()
    assert [(n.session, n.symbol, n.reason) for n in r.order_notes] == [
        (date(2024, 2, 1), "BBB", "deferred_no_bar"),
        (date(2024, 2, 2), "BBB", "reduced_for_cash"),
    ]
    assert r.order_notes[1].quantity == D(58)
    # Feb 15 dividend: 198 shares held at the previous close * 2.00 = 396.00 SEK.
    (ev,) = r.cash_events
    assert (ev.session, ev.symbol, ev.kind, ev.amount) == (
        date(2024, 2, 15),
        "AAA",
        "dividend",
        D("396.00"),
    )


def test_cash_positions_and_equity_exact() -> None:
    r = run()
    by_day = {p.session: p for p in r.equity_curve}
    # Cash in SEK after each fill session; EUR stays 0.00.
    # Jan 3: 100 000 - 40 020 - 50 050 = 9930.00
    # Feb 1: 9930 + 22 208.89 = 32 138.89
    # Feb 2: 32 138.89 - 32 118.00 = 20.89
    # Feb 15: 20.89 + 396.00 = 416.89
    # Mar 1: 416.89 + 1286.80 - 1210.00 = 493.69
    expected_cash = {
        date(2024, 1, 3): D("9930.00"),
        date(2024, 2, 1): D("32138.89"),
        date(2024, 2, 2): D("20.89"),
        date(2024, 2, 15): D("416.89"),
        date(2024, 3, 1): D("493.69"),
    }
    for day, cash in expected_cash.items():
        assert by_day[day].cash["SEK"] == cash
        assert by_day[day].cash.get("EUR", D(0)) == 0
    assert dict(by_day[date(2024, 1, 3)].positions) == {"AAA": D(400), "BBB": D(100)}
    assert dict(by_day[date(2024, 2, 1)].positions) == {"AAA": D(198), "BBB": D(100)}
    assert dict(by_day[date(2024, 2, 2)].positions) == {"AAA": D(198), "BBB": D(153)}
    assert dict(by_day[date(2024, 3, 1)].positions) == {"AAA": D(208), "BBB": D(151)}
    # Month-end equity (closes carried, FX of that day):
    # Jan 31: 400*110 + 100*55*10 + 9930.00 = 44 000 + 55 000 + 9930 = 108 930.00
    assert by_day[date(2024, 1, 31)].total_value_sek == D("108930.00")
    # Feb 29: 198*120 + 153*60*11 + 416.89 = 23 760 + 100 980 + 416.89 = 125 156.89
    assert by_day[date(2024, 2, 29)].total_value_sek == D("125156.89")
    # Mar 28: 208*130 + 151*65*12 + 493.69 = 27 040 + 117 780 + 493.69 = 145 313.69
    assert by_day[date(2024, 3, 28)].total_value_sek == D("145313.69")
    assert len(r.equity_curve) == len(SESSIONS)
