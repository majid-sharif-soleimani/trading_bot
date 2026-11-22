from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import bar

from tradingbot.backtest.corporate_actions import derive_corporate_actions

D1, D2, D3 = date(2024, 5, 2), date(2024, 5, 3), date(2024, 5, 6)


# Note: tests/fixtures/yahoo_dividend.json has adj_close rounded to 3 dp and implies 0.205 for
# a 0.2 dividend. Do not change the derivation to match it; this fixture is exact.
def test_dividend_round_trips_yahoo_convention() -> None:
    # Dividend 2.00 on close_prev 100.00: factor before ex-date = 1 - 2/100 = 0.98,
    # so adj_close of the earlier bar is 98.00 and r = 0.98 / 1 -> 100 * (1 - 0.98) = 2.0000.
    bars = [bar(D1, "100", "100", "98.00"), bar(D2, "99", "99", "99")]
    acts = derive_corporate_actions(bars, symbol="X")
    assert acts.splits == ()
    (div,) = acts.dividends
    assert (div.symbol, div.ex_date, div.amount) == ("X", D2, D("2.0000"))


def test_dividend_amount_rounded_to_four_places() -> None:
    # close_prev 103.00, dividend 0.2 -> adj 103 * (1 - 0.2/103) = 102.8 -> amount 0.2000.
    bars = [bar(D1, "103", "103", "102.8"), bar(D2, "103", "103", "103")]
    (div,) = derive_corporate_actions(bars, symbol="X").dividends
    assert div.amount == D("0.2000")


def test_forward_split_detected() -> None:
    bars = [bar(D1, "100", "100", "50"), bar(D2, "50", "50", "50")]
    (spl,) = derive_corporate_actions(bars, symbol="X").splits
    assert (spl.day, spl.ratio) == (D2, D(2))


def test_reverse_split_detected() -> None:
    bars = [bar(D1, "10", "10", "100"), bar(D2, "100", "100", "100")]
    (spl,) = derive_corporate_actions(bars, symbol="X").splits
    assert spl.ratio == D("0.1")


def test_no_change_within_tolerance() -> None:
    bars = [bar(D1, "100", "100", "99.9999"), bar(D2, "100", "100", "100")]
    acts = derive_corporate_actions(bars, symbol="X")
    assert acts.dividends == () and acts.splits == ()


def test_factor_moving_the_wrong_way_raises() -> None:
    bars = [bar(D1, "100", "100", "105"), bar(D2, "100", "100", "100")]
    with pytest.raises(ValueError, match="wrong way"):
        derive_corporate_actions(bars, symbol="X")


def test_unordered_bars_raise() -> None:
    with pytest.raises(ValueError):
        derive_corporate_actions([bar(D2, "1"), bar(D1, "1")], symbol="X")
