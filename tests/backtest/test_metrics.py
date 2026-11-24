"""Golden and edge-case tests for backtest metrics (T2.5)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from tradingbot.backtest.costs import FillCosts
from tradingbot.backtest.engine import BacktestResult, EquityPoint, Fill
from tradingbot.backtest.metrics import compute_metrics, value_series_metrics
from tradingbot.domain.side import Side

D = Decimal
SESSIONS = [date(2024, 1, d) for d in (2, 3, 4, 5, 8, 9, 10, 11)]


def close(actual: Decimal | None, expected: str, rel: str = "1e-12") -> None:
    assert actual is not None
    e = D(expected)
    assert abs(actual - e) <= D(rel) * abs(e), (actual, e)


def sessions_result(values: list[str], fills: tuple[Fill, ...] = ()) -> BacktestResult:
    curve = tuple(
        EquityPoint(d, D(v), {}, {}) for d, v in zip(SESSIONS[: len(values)], values, strict=True)
    )
    return BacktestResult(curve, fills, (), (), (), "test")


def make_fill(
    side: Side,
    ccy: str,
    notional: str,
    commission: str,
    slippage: str,
    converted: str,
    sek: str,
    fee: str,
) -> Fill:
    costs = FillCosts(
        side=side,
        quantity=D(1),
        currency=ccy,
        ref_price=D(1),
        fill_price=D(1),
        notional=D(notional),
        ref_notional=D(notional),
        slippage_cost=D(slippage),
        commission=D(commission),
        commission_currency=ccy,
        converted_ccy=D(converted),
        sek_equiv=D(sek),
        fx_fee=D(fee),
        net_cash={},
    )
    return Fill(SESSIONS[1], "X", side, D(1), costs)


GOLDEN_VALUES = ["1000", "1100", "1000", "900", "990", "1100", "1210", "1089"]
FILLS = (
    make_fill(Side.BUY, "SEK", "1000.00", "1.00", "0.50", "1001.00", "1001.00", "0.00"),
    # EUR sell at implied FX 1089/99 = 11
    make_fill(Side.SELL, "EUR", "100.00", "1.00", "0.10", "99.00", "1089.00", "2.00"),
)


def test_golden() -> None:
    m = compute_metrics(sessions_result(GOLDEN_VALUES, FILLS), D(1000))
    # Path: 1000(start) 1000 1100 1000 900 990 1100 1210 1089; Jan 2 -> Jan 11 = 9 days.
    assert m.calendar_days == 9 and m.sessions == 8
    assert m.total_return == D("0.089")  # 1089/1000 - 1
    close(m.cagr, "30.82107057309960800996")  # 1.089^(365.25/9) - 1
    # Max drawdown: peak 1100 (Jan 3), trough 900 (Jan 5): 200/1100 = 2/11.
    close(m.max_drawdown, "0.18181818181818181818")
    assert (m.drawdown_peak_date, m.drawdown_trough_date) == (date(2024, 1, 3), date(2024, 1, 5))
    # Back to 1100 on Jan 9: 4 calendar days, 2 sessions after the trough.
    assert (m.recovered, m.recovery_calendar_days, m.recovery_sessions) == (True, 4, 2)
    # Peak Jan 3 (index 2) to recovery Jan 9 (index 6) = 4 sessions; last episode is 1.
    assert m.longest_drawdown_sessions == 4
    # Returns: 0, .1, -1/11, -.1, .1, 1/9, .1, -.1 (n=8)
    close(m.sharpe, "2.405824738922943081875")
    close(m.sortino, "4.012792247853288628167")
    close(m.calmar, "169.51588815204784405478")  # CAGR / (2/11)
    # P&L: 0 +100 -100 -100 +90 +110 +110 -121 -> gains 410, losses 321.
    close(m.profit_factor, "1.2772585669781931464174")
    assert (m.n_trades, m.n_buys, m.n_sells) == (2, 1, 1)
    # Traded: 1000 + 100*11 = 2100. Average value 8389/8. Turnover = 1050/(8389/8)/(9/365.25).
    assert m.total_traded_sek == D("2100.00")
    close(m.turnover, "40.636547860293241149123")
    # Commission 1 + 1*11 = 12; slippage 0.5 + 0.1*11 = 1.6; fx fee 2; total 15.6.
    assert (m.commission_sek, m.slippage_sek, m.fx_fee_sek) == (D("12.00"), D("1.60"), D("2.00"))
    assert m.total_costs_sek == D("15.60")
    close(m.cost_share, "0.14913957934990439770554")  # 15.6 / (89 + 15.6)


def test_never_recovered() -> None:
    m = compute_metrics(sessions_result(["1000", "1200", "900", "1000"]), D(1000))
    assert m.max_drawdown == D("0.25")  # 300/1200
    assert (m.recovered, m.recovery_calendar_days, m.recovery_sessions) == (False, None, None)
    assert m.longest_drawdown_sessions == 2  # peak idx 2 -> end idx 4


def test_zero_volatility() -> None:
    m = compute_metrics(sessions_result(["1000"] * 4), D(1000))
    assert m.sharpe is None and m.sortino is None and m.calmar is None
    assert m.max_drawdown == 0 and m.recovered and m.profit_factor is None


def test_no_losing_days() -> None:
    m = compute_metrics(sessions_result(["1000", "1010", "1030"]), D(1000))
    assert m.profit_factor is None
    assert m.sortino is None  # no downside
    assert m.sharpe is not None and m.max_drawdown == 0 and m.calmar is None


def test_cost_share_none_when_gross_profit_not_positive() -> None:
    fill = make_fill(Side.BUY, "SEK", "100.00", "5.00", "0.00", "105.00", "105.00", "0.00")
    m = compute_metrics(sessions_result(["1000", "995"], (fill,)), D(1000))
    # gross = -5 + 5 = 0
    assert m.total_costs_sek == D("5.00") and m.cost_share is None


def test_risk_free_rate() -> None:
    base = compute_metrics(sessions_result(GOLDEN_VALUES), D(1000))
    m = compute_metrics(sessions_result(GOLDEN_VALUES), D(1000), risk_free_annual=D("0.05"))
    # rf_daily = 1.05^(1/252) - 1 = 0.000193630506544079874...; stdev is shift invariant.
    close(m.sharpe, "2.374820863143085004326")
    assert m.sharpe is not None and base.sharpe is not None and m.sharpe < base.sharpe


def test_benchmark_series() -> None:
    series = [(SESSIONS[i], D(v)) for i, v in enumerate(["100", "110", "99", "108.9"])]
    m = value_series_metrics(series)
    assert m.start_value == D(100) and m.sessions == 3 and m.calendar_days == 3
    close(m.total_return, "0.089")
    assert m.max_drawdown == D("0.1") and m.n_trades == 0 and m.total_costs_sek == 0
    # 3 returns: .1, -.1, .1
    assert m.sharpe is not None and m.cost_share is not None
    close(m.cost_share, "0")


def test_single_point() -> None:
    m = compute_metrics(sessions_result(["1050"]), D(1000))
    assert m.total_return == D("0.05")
    assert m.cagr is None and m.sharpe is None and m.sortino is None and m.turnover is None


def test_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        compute_metrics(sessions_result([]), D(1000))
    with pytest.raises(ValueError):
        compute_metrics(sessions_result(["1000", "0"]), D(1000))
    with pytest.raises(ValueError):
        compute_metrics(sessions_result(["1000"]), D(0))
    with pytest.raises(ValueError):
        value_series_metrics([])


def test_longest_drawdown_is_earlier_episode_with_flat_top() -> None:
    # Path: 1000 | 1000 1100 1000 900 1000 1100(flat top = recovery) 1100 1050 1100
    # Episode 1: peak idx 2 -> recovery idx 6 = 4 sessions. Flat 1100 at idx 7 is no episode.
    # Episode 2: peak idx 7 -> recovery idx 9 = 2 sessions.
    vals = ["1000", "1100", "1000", "900", "1000", "1100", "1100", "1050", "1100"]
    curve = tuple(
        EquityPoint(date(2024, 1, 1) + timedelta(days=i), D(v), {}, {}) for i, v in enumerate(vals)
    )
    m = compute_metrics(BacktestResult(curve, (), (), (), (), "t"), D(1000))
    assert m.longest_drawdown_sessions == 4
    assert m.recovered and m.recovery_sessions == 2


def test_series_date_and_rate_errors() -> None:
    d = SESSIONS
    with pytest.raises(ValueError, match="ascending"):
        value_series_metrics([(d[0], D(100)), (d[0], D(101))])
    with pytest.raises(ValueError, match="ascending"):
        value_series_metrics([(d[1], D(100)), (d[0], D(101))])
    with pytest.raises(ValueError, match="ascending"):
        value_series_metrics([(d[0], D(100)), (d[2], D(101)), (d[1], D(102))])
    with pytest.raises(ValueError, match="risk-free"):
        compute_metrics(sessions_result(["1000", "1001"]), D(1000), risk_free_annual=D(-1))


def test_bad_fill_costs_raise() -> None:
    zero = make_fill(Side.BUY, "EUR", "100.00", "0.00", "0.00", "0.00", "0.00", "0.00")
    with pytest.raises(ValueError, match="converted_ccy"):
        compute_metrics(sessions_result(["1000", "1001"], (zero,)), D(1000))
    mismatch = make_fill(Side.BUY, "EUR", "100.00", "1.00", "0.00", "99.00", "990.00", "0.00")
    object.__setattr__(mismatch.costs, "commission_currency", "SEK")
    with pytest.raises(ValueError, match="commission currency"):
        compute_metrics(sessions_result(["1000", "1001"], (mismatch,)), D(1000))
