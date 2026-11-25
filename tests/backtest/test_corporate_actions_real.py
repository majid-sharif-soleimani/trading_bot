"""Golden test of derive_corporate_actions on stored XACT Sverige rows around three ex-dates.

Rows are (day, open, high, low, close, adj_close) as stored. Issuer figures (SEK per unit):
2023-06-13 20.54; 2025-06-10 25.10 (xact.se release of 2025-01, news.cision.com c4098290);
2026-06-09 24.55 (news.cision.com c4296269). Each year is a separate excerpt.

Tolerance: adj_close comes from a float32-like source with spacing up to 6.1e-5 at 500-750,
so the rounding error is up to 3e-5 per value; the 4 dp quantization adds up to 5e-5, and
ordinary-day factor noise is about 1e-4 SEK. The bound of 0.0005 SEK covers all of these and is
far below the 0.01 SEK resolution of the published figures.
"""

from datetime import date
from decimal import Context, localcontext
from decimal import Decimal as D

import pytest
from engine_helpers import AAA, cost_config, fx_series

from tradingbot.backtest.corporate_actions import derive_corporate_actions
from tradingbot.backtest.engine import CashEventKind, Schedule, run_backtest
from tradingbot.domain.market import Bar
from tradingbot.domain.side import Side
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio

Row = tuple[str, str, str, str, str, str]
TOLERANCE = D("0.0005")

ROWS_2023: list[Row] = [
    ("2023-06-09", "577.59997600", "577.59997600", "573.40002400", "576.20001200", "498.30096400"),
    ("2023-06-12", "577.00000000", "579.00000000", "573.20001200", "575.09997600", "497.34973100"),
    ("2023-06-13", "559.50000000", "559.79998800", "555.00000000", "558.09997600", "500.52450600"),
    ("2023-06-14", "557.50000000", "558.09997600", "555.09997600", "557.20001200", "499.71737700"),
]
ROWS_2025: list[Row] = [
    ("2025-06-05", "637.29998800", "641.59997600", "634.29998800", "640.00000000", "595.18969700"),
    ("2025-06-09", "640.00000000", "643.29998800", "638.40002400", "640.59997600", "595.74768100"),
    ("2025-06-10", "627.59997600", "627.59997600", "613.00000000", "616.09997600", "596.32843000"),
    ("2025-06-11", "617.09997600", "618.40002400", "612.00000000", "612.70001200", "593.03753700"),
]
ROWS_2026: list[Row] = [
    ("2026-06-05", "771.70001200", "774.20001200", "766.40002400", "772.20001200", "747.41894500"),
    ("2026-06-08", "767.29998800", "767.29998800", "754.50000000", "765.00000000", "740.45001200"),
    ("2026-06-09", "740.79998800", "752.40002400", "733.00000000", "733.09997600", "733.09997600"),
    ("2026-06-10", "733.29998800", "734.50000000", "722.90002400", "729.40002400", "729.40002400"),
]


def _bars(rows: list[Row]) -> list[Bar]:
    return [
        Bar(date.fromisoformat(d), D(o), D(h), D(lo), D(c), D(a), 1000)
        for d, o, h, lo, c, a in rows
    ]


CASES = [
    (ROWS_2023, date(2023, 6, 13), D("20.54")),
    (ROWS_2025, date(2025, 6, 10), D("25.10")),
    (ROWS_2026, date(2026, 6, 9), D("24.55")),
]


@pytest.mark.parametrize(("rows", "ex_date", "published"), CASES)
def test_derived_dividend_matches_issuer_figure(
    rows: list[Row], ex_date: date, published: D
) -> None:
    acts = derive_corporate_actions(_bars(rows), symbol="XACT-SVERIGE")
    assert acts.splits == ()
    (div,) = acts.dividends
    assert div.ex_date == ex_date
    assert abs(div.amount - published) <= TOLERANCE


class _Hold:
    name = "hold"
    version = "1"

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        return TargetPortfolio({"AAA": D("1")})


def test_end_to_end_cash_credit_equals_quantity_times_published_dividend() -> None:
    # Real 2025 excerpt on instrument AAA (SEK): buy on the first session, hold through ex-date.
    real = _bars(ROWS_2025)
    sessions = [b.day for b in real]
    r = run_backtest(
        strategy=_Hold(),
        instruments=[AAA],
        bars={"AAA": real},
        fx_rates=fx_series(sessions, "1"),
        sessions=sessions,
        start=sessions[0],
        end=sessions[-1],
        schedule=Schedule.ONCE,
        initial_cash_sek=D("100000"),
        cost_config=cost_config(),
        corporate_actions={"AAA": derive_corporate_actions(real, symbol="AAA")},
    )
    (buy,) = [f for f in r.fills if f.side is Side.BUY]
    (ev,) = [e for e in r.cash_events if e.kind is CashEventKind.DIVIDEND]
    assert ev.session == date(2025, 6, 10)
    assert ev.quantity_before == buy.quantity > 0
    assert abs(ev.amount - buy.quantity * D("25.10")) <= buy.quantity * TOLERANCE


def test_derivation_ignores_a_low_precision_ambient_context() -> None:
    expected = derive_corporate_actions(_bars(ROWS_2025), symbol="X")
    with localcontext(Context(prec=6)):
        assert derive_corporate_actions(_bars(ROWS_2025), symbol="X") == expected
