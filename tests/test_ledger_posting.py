"""Golden and rejection tests for the pure posting layer (hand-computed expected lines)."""

from datetime import date
from decimal import Decimal

import pytest

from tradingbot.ledger.posting import (
    AccountKey,
    EntryDraft,
    Leg,
    LineDraft,
    build_entry,
    post_deposit,
    post_withdrawal,
    reverse,
)

D = Decimal
DAY = date(2024, 1, 2)
T = "t1"


def acc(kind: str, ccy: str = "SEK", instrument: int | None = None) -> AccountKey:
    return AccountKey(T, kind, ccy, instrument)


def sek(kind: str, amount: str) -> LineDraft:
    return LineDraft(acc(kind), D(amount), D(1), D(amount))


def rows(entry: EntryDraft) -> list[tuple[str, str, str, str, str]]:
    return [
        (ln.account.kind, ln.currency, str(ln.amount), str(ln.fx_rate_sek), str(ln.amount_sek))
        for ln in entry.lines
    ]


def test_deposit_golden() -> None:
    event, (entry,) = post_deposit(T, D("1000.005"), DAY, "manual", broker_id="d1")
    assert (event.event_type, event.broker_id) == ("deposit", "d1")
    assert event.payload == {"trader_id": T, "amount": "1000.01", "currency": "SEK"}
    assert rows(entry) == [
        ("cash", "SEK", "1000.01", "1", "1000.01"),
        ("allocated_capital", "SEK", "-1000.01", "1", "-1000.01"),
    ]


def test_withdrawal_golden() -> None:
    event, (entry,) = post_withdrawal(T, D("250"), DAY, "manual")
    assert event.event_type == "withdrawal"
    assert rows(entry) == [
        ("cash", "SEK", "-250.00", "1", "-250.00"),
        ("allocated_capital", "SEK", "250.00", "1", "250.00"),
    ]


@pytest.mark.parametrize("amount", ["0", "-5", "0.004"])
def test_capital_move_rejects_non_positive(amount: str) -> None:
    with pytest.raises(ValueError, match="positive"):
        post_deposit(T, D(amount), DAY, "manual")


@pytest.mark.parametrize("amount", ["NaN", "sNaN", "Infinity", "-Infinity"])
def test_rejects_non_finite_amounts_before_rounding(amount: str) -> None:
    with pytest.raises(ValueError, match="not finite"):
        post_withdrawal(T, D(amount), DAY, "manual")
    with pytest.raises(ValueError, match="not finite"):
        build_entry(DAY, "x", [Leg(acc("cash"), D(amount)), Leg(acc("allocated_capital"), D(1))])


def test_conversion_example_from_design_doc() -> None:
    legs = [
        Leg(acc("cash", "EUR"), D("-100")),
        Leg(acc("fx_exchange", "EUR"), D("100")),
        Leg(acc("fx_exchange"), D("-1100")),
        Leg(acc("cash"), D("1100")),
    ]
    entry = build_entry(DAY, "EUR->SEK", legs, {"EUR": D("11.00")})
    assert rows(entry) == [
        ("cash", "EUR", "-100.00", "11.00", "-1100.00"),
        ("fx_exchange", "EUR", "100.00", "11.00", "1100.00"),
        ("fx_exchange", "SEK", "-1100.00", "1", "-1100.00"),
        ("cash", "SEK", "1100.00", "1", "1100.00"),
    ]


def test_rounding_line_absorbs_residue() -> None:
    # 0.35 * 11.2345 = 3.932075 -> 3.93; 100.02 * 11.2345 = 1123.67469 -> 1123.67;
    # -100.37 * 11.2345 = -1127.606765 -> -1127.61; sum -0.01 -> rounding +0.01.
    legs = [
        Leg(acc("commissions", "EUR"), D("0.35")),
        Leg(acc("side_costs", "EUR"), D("100.02")),
        Leg(acc("cash", "EUR"), D("-100.37")),
    ]
    entry = build_entry(DAY, "eur costs", legs, {"EUR": D("11.2345")})
    assert rows(entry) == [
        ("commissions", "EUR", "0.35", "11.2345", "3.93"),
        ("side_costs", "EUR", "100.02", "11.2345", "1123.67"),
        ("cash", "EUR", "-100.37", "11.2345", "-1127.61"),
        ("rounding", "SEK", "0.01", "1", "0.01"),
    ]
    assert entry.lines[-1].account == acc("rounding")


def test_reversal_negates_lines_with_same_rates() -> None:
    legs = [Leg(acc("commissions", "EUR"), D("0.35")), Leg(acc("side_costs", "EUR"), D("100.02"))]
    legs.append(Leg(acc("cash", "EUR"), D("-100.37")))
    original = build_entry(DAY, "eur costs", legs, {"EUR": D("11.2345")})
    rev = reverse(original, date(2024, 1, 3), "Reversal: wrong account")
    assert rev.description == "Reversal: wrong account"
    assert rev.entry_date == date(2024, 1, 3)
    assert rows(rev) == [
        ("commissions", "EUR", "-0.35", "11.2345", "-3.93"),
        ("side_costs", "EUR", "-100.02", "11.2345", "-1123.67"),
        ("cash", "EUR", "100.37", "11.2345", "1127.61"),
        ("rounding", "SEK", "-0.01", "1", "-0.01"),
    ]


def test_reversal_negates_quantity() -> None:
    pos = acc("position", "SEK", 7)
    entry = EntryDraft(
        DAY, "buy", (LineDraft(pos, D("500"), D(1), D("500"), D("10")), sek("cash", "-500"))
    )
    assert reverse(entry, DAY, "undo").lines[0].quantity == D("-10")


def test_rejects_unbalanced_sek() -> None:
    with pytest.raises(ValueError, match="SEK total is 1"):
        EntryDraft(DAY, "x", (sek("cash", "100"), sek("allocated_capital", "-99")))


def test_rejects_unbalanced_foreign_currency() -> None:
    eur = acc("cash", "EUR")
    lines = (
        LineDraft(eur, D("100"), D(11), D("1100")),
        LineDraft(eur, D("-99"), D(11), D("-1089")),
        sek("fx_result", "-11"),
    )
    with pytest.raises(ValueError, match="EUR lines sum to 1"):
        EntryDraft(DAY, "x", lines)


def test_rejects_mixed_rates_per_currency() -> None:
    lines = (
        LineDraft(acc("cash", "EUR"), D("100"), D(11), D("1100")),
        LineDraft(acc("fx_exchange", "EUR"), D("-100"), D(10), D("-1000")),
        sek("fx_result", "-100"),
    )
    with pytest.raises(ValueError, match="several fx rates"):
        EntryDraft(DAY, "x", lines)


def test_rounding_bound_exceeded() -> None:
    legs = [Leg(acc("cash", "EUR"), D("100")), Leg(acc("fx_exchange", "EUR"), D("-99"))]
    with pytest.raises(ValueError, match="exceeds rounding bound"):
        build_entry(DAY, "x", legs, {"EUR": D(11)})


def test_rounding_line_never_absorbs_sek_imbalance() -> None:
    legs = [
        Leg(acc("cash", "USD"), D("10")),
        Leg(acc("fx_exchange", "USD"), D("-10")),
        Leg(acc("cash"), D("1.00")),
        Leg(acc("commissions"), D("-0.99")),
    ]
    with pytest.raises(ValueError, match=r"SEK legs sum to 0\.01"):
        build_entry(DAY, "x", legs, {"USD": D("10.123")})


def test_validate_rejects_sek_imbalance_hidden_in_rounding_line() -> None:
    eur = (
        LineDraft(acc("cash", "EUR"), D("1"), D(11), D("11")),
        LineDraft(acc("fx_exchange", "EUR"), D("-1"), D(11), D("-11")),
    )
    with pytest.raises(ValueError, match=r"non-rounding SEK lines sum to -0\.01"):
        EntryDraft(DAY, "x", (*eur, sek("rounding", "0.01"), sek("cash", "-0.01")))


def test_rejects_entry_spanning_traders() -> None:
    other = LineDraft(AccountKey("t2", "allocated_capital", "SEK"), D(-1), D(1), D(-1))
    with pytest.raises(ValueError, match="several traders"):
        EntryDraft(DAY, "x", (sek("cash", "1"), other))
    with pytest.raises(ValueError, match="several traders"):
        build_entry(DAY, "x", [Leg(acc("cash"), D(1)), Leg(other.account, D(-1))])


def test_rejects_oversized_or_foreign_rounding_line() -> None:
    eur = (
        LineDraft(acc("cash", "EUR"), D("0.35"), D("11.2345"), D("3.93")),
        LineDraft(acc("side_costs", "EUR"), D("-0.35"), D("11.2345"), D("-3.93")),
    )
    with pytest.raises(ValueError, match="rounding line"):
        EntryDraft(DAY, "x", (*eur, sek("rounding", "0.02"), sek("cash", "-0.02")))
    with pytest.raises(ValueError, match="rounding line"):
        EntryDraft(DAY, "x", (sek("rounding", "0.01"), sek("cash", "-0.01")))
    eur_rounding = LineDraft(acc("rounding", "EUR"), D("0.01"), D(11), D("0.11"))
    with pytest.raises(ValueError, match="rounding line"):
        EntryDraft(DAY, "x", (*eur, eur_rounding, sek("cash", "-0.11")))


def test_reversal_requires_reason() -> None:
    entry = EntryDraft(DAY, "x", (sek("cash", "1"), sek("allocated_capital", "-1")))
    with pytest.raises(ValueError, match="reason"):
        reverse(entry, DAY, " ")


@pytest.mark.parametrize("rate", ["0", "-11", "Infinity", "NaN", "sNaN"])
def test_rejects_bad_rate(rate: str) -> None:
    legs = [Leg(acc("cash", "EUR"), D("1")), Leg(acc("fx_exchange", "EUR"), D("-1"))]
    with pytest.raises(ValueError, match="positive"):
        build_entry(DAY, "x", legs, {"EUR": D(rate)})


def test_rejects_missing_or_non_unit_sek_rate() -> None:
    legs = [Leg(acc("cash", "EUR"), D("1")), Leg(acc("fx_exchange", "EUR"), D("-1"))]
    with pytest.raises(ValueError, match="no fx rate"):
        build_entry(DAY, "x", legs)
    with pytest.raises(ValueError, match="SEK rate must be 1"):
        build_entry(DAY, "x", legs, {"EUR": D(11), "SEK": D(2)})


@pytest.mark.parametrize(
    ("lines", "match"),
    [
        ((sek("cash", "1"),), "at least two lines"),
        ((sek("cash", "1.001"), sek("allocated_capital", "-1.001")), "rounded to 0.01"),
        ((sek("cash", "NaN"), sek("allocated_capital", "1")), "not finite"),
        ((sek("cash", "sNaN"), sek("allocated_capital", "1")), "not finite"),
        ((sek("cash", "Infinity"), sek("allocated_capital", "1")), "not finite"),
        ((sek("cash", "0"), sek("allocated_capital", "0")), "zero amount"),
        (
            (LineDraft(acc("cash"), D(1), D(2), D(2)), sek("allocated_capital", "-1")),
            "SEK line needs fx 1",
        ),
        (
            (
                LineDraft(acc("cash", "EUR"), D(1), D(11), D(12)),
                LineDraft(acc("fx_exchange", "EUR"), D(-1), D(11), D(-12)),
            ),
            "amount_sek 12",
        ),
        (
            (
                LineDraft(acc("cash", "EUR"), D("0.35"), D("11.2345"), D("3.932")),
                LineDraft(acc("fx_exchange", "EUR"), D("-0.35"), D("11.2345"), D("-3.932")),
            ),
            "rounded to 0.01",
        ),
        (
            (
                # 0.50 * 1.01 = 0.505 -> 0.51; 0.50 is within the DB's 0.005 but not exact
                LineDraft(acc("cash", "EUR"), D("0.50"), D("1.01"), D("0.50")),
                LineDraft(acc("fx_exchange", "EUR"), D("-0.50"), D("1.01"), D("-0.50")),
            ),
            "amount_sek 0.50",
        ),
        (
            (LineDraft(acc("cash"), D(1), D(1), D(1), D(1)), sek("allocated_capital", "-1")),
            "quantity only and always",
        ),
        (
            (LineDraft(acc("position", "SEK", 7), D(1), D(1), D(1)), sek("cash", "-1")),
            "quantity only and always",
        ),
        (
            (LineDraft(acc("position", "SEK", 7), D(1), D(1), D(1), D(-2)), sek("cash", "-1")),
            "differ in sign",
        ),
        (
            (LineDraft(acc("position", "SEK", 7), D(0), D(1), D(0), D(0)), sek("cash", "0")),
            "non-zero",
        ),
    ],
)
def test_rejects_invalid_lines(lines: tuple[LineDraft, ...], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        EntryDraft(DAY, "x", lines)


def test_zero_amount_position_line_with_quantity_is_valid() -> None:
    pos = acc("position", "SEK", 7)
    EntryDraft(
        DAY,
        "split",
        (LineDraft(pos, D(0), D(1), D(0), D("10")), LineDraft(pos, D(0), D(1), D(0), D("-5"))),
    )


@pytest.mark.parametrize(
    ("kind", "ccy", "instrument"),
    [("bogus", "SEK", None), ("cash", "sek", None), ("position", "SEK", None), ("cash", "SEK", 1)],
)
def test_account_key_validation(kind: str, ccy: str, instrument: int | None) -> None:
    with pytest.raises(ValueError):
        AccountKey(T, kind, ccy, instrument)
