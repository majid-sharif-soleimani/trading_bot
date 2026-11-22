"""Golden and rejection tests for the cash and FX posting rules (hand-computed expected lines)."""

from datetime import date
from decimal import Decimal

import pytest

from tradingbot.ledger.posting import EntryDraft, reverse
from tradingbot.ledger.posting_cash import (
    post_commission,
    post_dividend,
    post_fx_conversion,
    post_side_cost,
    post_withholding_tax,
)

D = Decimal
DAY = date(2024, 1, 2)
T = "t1"


def rows(entry: EntryDraft) -> list[tuple[str, str, str, str]]:
    return [
        (ln.account.kind, ln.currency, str(ln.amount), str(ln.amount_sek)) for ln in entry.lines
    ]


def test_commission_golden_g1() -> None:
    event, (entry,) = post_commission(T, D("3"), "EUR", D("11.2345"), DAY, "ibkr", broker_id="c1")
    assert (event.event_type, event.broker_id, entry.entry_date) == ("commission", "c1", DAY)
    assert event.payload == {
        "trader_id": T,
        "amount": "3.00",
        "currency": "EUR",
        "fx_rate_sek": "11.2345",
    }
    assert rows(entry) == [
        ("commissions", "EUR", "3.00", "33.70"),
        ("cash", "EUR", "-3.00", "-33.70"),
    ]


def test_side_cost_golden_g2() -> None:
    event, (entry,) = post_side_cost(T, D("125.50"), "SEK", None, DAY, "manual", "LLM API")
    assert event.event_type == "side_cost"
    assert event.payload["label"] == "LLM API"
    assert "LLM API" in entry.description
    assert rows(entry) == [
        ("side_costs", "SEK", "125.50", "125.50"),
        ("cash", "SEK", "-125.50", "-125.50"),
    ]


def g3() -> tuple[EntryDraft, dict[str, object]]:
    event, (entry,) = post_dividend(
        T, 42, D("15.355"), D("2.304"), "USD", D("11.2347"), DAY, "ibkr", broker_id="dv1"
    )
    assert event.event_type == "dividend"
    return entry, dict(event.payload)


def test_dividend_golden_g3() -> None:
    entry, payload = g3()
    assert payload == {
        "trader_id": T,
        "instrument_id": 42,
        "gross": "15.36",
        "withholding": "2.30",
        "net": "13.06",
        "currency": "USD",
        "fx_rate_sek": "11.2347",
    }
    assert rows(entry) == [
        ("dividends", "USD", "-15.36", "-172.56"),
        ("withholding_tax", "USD", "2.30", "25.84"),
        ("cash", "USD", "13.06", "146.73"),
        ("rounding", "SEK", "-0.01", "-0.01"),
    ]


def test_dividend_without_withholding_g4() -> None:
    _, (entry,) = post_dividend(T, 42, D("10"), D("0"), "SEK", None, DAY, "ibkr")
    assert rows(entry) == [
        ("dividends", "SEK", "-10.00", "-10.00"),
        ("cash", "SEK", "10.00", "10.00"),
    ]


def test_withholding_tax_charge_and_refund() -> None:
    event, (entry,) = post_withholding_tax(T, 42, D("2.30"), "USD", D("10"), DAY, "ibkr")
    assert (event.event_type, event.payload["instrument_id"]) == ("withholding_tax", 42)
    assert rows(entry) == [
        ("withholding_tax", "USD", "2.30", "23.00"),
        ("cash", "USD", "-2.30", "-23.00"),
    ]
    _, (refund,) = post_withholding_tax(T, 42, D("-1.5"), "USD", D("10"), DAY, "ibkr")
    assert rows(refund) == [
        ("withholding_tax", "USD", "-1.50", "-15.00"),
        ("cash", "USD", "1.50", "15.00"),
    ]


def test_fx_sek_to_eur_g5() -> None:
    event, (entry,) = post_fx_conversion(
        T, D("11000"), "SEK", D("1000"), "EUR", {"EUR": D("10.95")}, DAY, "ibkr"
    )
    assert event.event_type == "fx_conversion"
    assert event.payload["executed_rate_sell_per_buy"] == "11.0000000000"
    assert rows(entry) == [
        ("cash", "SEK", "-11000.00", "-11000.00"),
        ("fx_exchange", "SEK", "10950.00", "10950.00"),
        ("fx_exchange", "EUR", "-1000.00", "-10950.00"),
        ("cash", "EUR", "1000.00", "10950.00"),
        ("fx_result", "SEK", "50.00", "50.00"),
    ]


def test_fx_eur_to_sek_at_fixing_g6() -> None:
    _, (entry,) = post_fx_conversion(
        T, D("100"), "EUR", D("1100"), "SEK", {"EUR": D("11.00")}, DAY, "ibkr"
    )
    assert rows(entry) == [
        ("cash", "EUR", "-100.00", "-1100.00"),
        ("fx_exchange", "EUR", "100.00", "1100.00"),
        ("fx_exchange", "SEK", "-1100.00", "-1100.00"),
        ("cash", "SEK", "1100.00", "1100.00"),
    ]


def g7() -> EntryDraft:
    rates = {"EUR": D("11.2345"), "USD": D("10.3812")}
    event, (entry,) = post_fx_conversion(
        T, D("1000"), "EUR", D("1083.47"), "USD", rates, DAY, "ibkr", broker_id="fx1"
    )
    assert event.payload["rates"] == {"EUR": "11.2345", "USD": "10.3812"}
    assert event.payload["executed_rate_sell_per_buy"] == "0.9229604881"
    return entry


def test_fx_eur_to_usd_g7() -> None:
    entry = g7()
    assert rows(entry) == [
        ("cash", "EUR", "-1000.00", "-11234.50"),
        ("fx_exchange", "EUR", "1000.00", "11234.50"),
        ("fx_exchange", "USD", "-1083.47", "-11247.72"),
        ("cash", "USD", "1083.47", "11247.72"),
        ("fx_result", "SEK", "-13.22", "-13.22"),
        ("fx_exchange", "SEK", "13.22", "13.22"),
    ]
    fx_sek = sum((ln.amount_sek for ln in entry.lines if ln.account.kind == "fx_exchange"), D(0))
    assert fx_sek == 0


def test_fx_fee_merges_into_cash_sek_g8() -> None:
    event, (entry,) = post_fx_conversion(
        T, D("11000"), "SEK", D("1000"), "EUR", {"EUR": D("10.95")}, DAY, "ibkr", fee_sek=D(20)
    )
    assert event.payload["fee_sek"] == "20.00"
    assert rows(entry) == [
        ("cash", "SEK", "-11020.00", "-11020.00"),
        ("fx_exchange", "SEK", "10950.00", "10950.00"),
        ("fx_exchange", "EUR", "-1000.00", "-10950.00"),
        ("cash", "EUR", "1000.00", "10950.00"),
        ("fx_result", "SEK", "50.00", "50.00"),
        ("fx_costs", "SEK", "20.00", "20.00"),
    ]


def test_reversals_of_g3_and_g7_validate() -> None:
    for entry in (g3()[0], g7()):
        rev = reverse(entry, date(2024, 1, 3), "Reversal: test")
        assert [ln.amount for ln in rev.lines] == [-ln.amount for ln in entry.lines]
        assert [ln.amount_sek for ln in rev.lines] == [-ln.amount_sek for ln in entry.lines]
        assert [ln.fx_rate_sek for ln in rev.lines] == [ln.fx_rate_sek for ln in entry.lines]
    rev_g3 = reverse(g3()[0], date(2024, 1, 3), "Reversal: test")
    assert rows(rev_g3)[-1] == ("rounding", "SEK", "0.01", "0.01")


def test_fx_cross_at_equal_sek_value_has_no_fx_result() -> None:
    # 100 EUR * 11 = 1100.00 SEK = 110 USD * 10, so d == 0 and both SEK legs are dropped.
    rates = {"EUR": D(11), "USD": D(10)}
    event, (entry,) = post_fx_conversion(T, D(100), "EUR", D(110), "USD", rates, DAY, "x")
    assert event.payload["fx_result_sek"] == "0.00"
    assert rows(entry) == [
        ("cash", "EUR", "-100.00", "-1100.00"),
        ("fx_exchange", "EUR", "100.00", "1100.00"),
        ("fx_exchange", "USD", "-110.00", "-1100.00"),
        ("cash", "USD", "110.00", "1100.00"),
    ]


def test_fx_cross_with_fee_g7() -> None:
    rates = {"EUR": D("11.2345"), "USD": D("10.3812")}
    _, (entry,) = post_fx_conversion(
        T, D(1000), "EUR", D("1083.47"), "USD", rates, DAY, "x", fee_sek=D(20)
    )
    assert rows(entry) == [
        *rows(g7()),
        ("fx_costs", "SEK", "20.00", "20.00"),
        ("cash", "SEK", "-20.00", "-20.00"),
    ]


def test_withholding_refund_at_other_fixing_keeps_historical_sek() -> None:
    _, (charge,) = post_withholding_tax(T, 42, D("2.30"), "USD", D("10"), DAY, "ibkr")
    _, (refund,) = post_withholding_tax(T, 42, D("-2.30"), "USD", D("10.5"), DAY, "ibkr")
    assert rows(refund) == [
        ("withholding_tax", "USD", "-2.30", "-24.15"),
        ("cash", "USD", "2.30", "24.15"),
    ]
    wht_sek = charge.lines[0].amount_sek + refund.lines[0].amount_sek
    assert (charge.lines[0].amount + refund.lines[0].amount, wht_sek) == (0, D("-1.15"))


@pytest.mark.parametrize("amount", ["0", "-1", "0.004"])
def test_cost_postings_reject_non_positive(amount: str) -> None:
    with pytest.raises(ValueError, match="positive"):
        post_commission(T, D(amount), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="positive"):
        post_side_cost(T, D(amount), "SEK", None, DAY, "x", "data")
    with pytest.raises(ValueError, match="positive"):
        post_dividend(T, 1, D(amount), D(0), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="positive"):
        post_fx_conversion(T, D(amount), "SEK", D(1), "EUR", {"EUR": D(11)}, DAY, "x")
    with pytest.raises(ValueError, match="positive"):
        post_fx_conversion(T, D(11), "SEK", D(amount), "EUR", {"EUR": D(11)}, DAY, "x")
    with pytest.raises(ValueError, match="positive"):
        post_fx_conversion(T, D(11), "SEK", D(1), "EUR", {"EUR": D(11)}, DAY, "x", D(amount))


def test_withholding_rules() -> None:
    with pytest.raises(ValueError, match="withholding"):
        post_dividend(T, 1, D("10"), D("10.001"), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="withholding"):
        post_dividend(T, 1, D("10"), D("-1"), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="non-zero"):
        post_withholding_tax(T, 1, D("0.004"), "SEK", None, DAY, "x")


def test_fx_rejects_same_currency() -> None:
    with pytest.raises(ValueError, match="same currency"):
        post_fx_conversion(T, D(1), "EUR", D(1), "EUR", {"EUR": D(11)}, DAY, "x")


@pytest.mark.parametrize("rate", [None, "0", "-1", "NaN", "Infinity"])
def test_rejects_missing_or_bad_rate(rate: str | None) -> None:
    r = None if rate is None else D(rate)
    with pytest.raises(ValueError, match="rate"):
        post_commission(T, D(1), "EUR", r, DAY, "x")
    rates = {} if r is None else {"EUR": r}
    with pytest.raises(ValueError, match="rate"):
        post_fx_conversion(T, D(11), "SEK", D(1), "EUR", rates, DAY, "x")


def test_sek_rejects_non_unit_rate() -> None:
    with pytest.raises(ValueError, match="rate"):
        post_commission(T, D(1), "SEK", D(2), DAY, "x")


@pytest.mark.parametrize("bad", ["NaN", "sNaN", "Infinity"])
def test_rejects_non_finite_inputs(bad: str) -> None:
    with pytest.raises(ValueError, match="not finite"):
        post_commission(T, D(bad), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="not finite"):
        post_dividend(T, 1, D(10), D(bad), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="not finite"):
        post_withholding_tax(T, 1, D(bad), "SEK", None, DAY, "x")
    with pytest.raises(ValueError, match="not finite"):
        post_fx_conversion(T, D(11), "SEK", D(bad), "EUR", {"EUR": D(11)}, DAY, "x")
