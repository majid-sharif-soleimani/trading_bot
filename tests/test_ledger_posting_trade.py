"""Golden tests for fill and split postings (all expected values hand-computed)."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from tradingbot.ledger.posting import EntryDraft
from tradingbot.ledger.posting_trade import (
    Conversion,
    PositionState,
    post_fill,
    post_split,
)

D = Decimal
DAY = date(2024, 1, 2)
EMPTY = PositionState()


def lines(entry: EntryDraft) -> list[tuple[str, str, str, str | None]]:
    """(kind, currency, amount, quantity) per line, in order; SEK lines carry their SEK value."""
    return [
        (
            ln.account.kind,
            ln.currency,
            str(ln.amount),
            None if ln.quantity is None else str(ln.quantity),
        )
        for ln in entry.lines
    ]


def fill(**kw: Any) -> Any:
    args: dict[str, Any] = {
        "trader_id": "t1",
        "instrument_id": 7,
        "side": "buy",
        "quantity": D(3),
        "notional": D("30"),
        "currency": "SEK",
        "fx_rate_sek": None,
        "position": EMPTY,
        "day": DAY,
        "source": "ibkr",
    }
    args.update(kw)
    if "price" not in kw:  # consistent with the notional (placeholder if quantity invalid)
        q = args["quantity"]
        args["price"] = D(args["notional"]) / q if q.is_finite() and q > 0 else D(1)
    return post_fill(**args)


def test_sek_buy() -> None:
    # position +1000.00 (q10), commissions +5.00, cash -(1000.00 + 5.00); 1000.004 rounds down
    out = fill(quantity=D(10), price=D("100"), notional=D("1000.004"), commission=D("5"))
    assert out.posting.event.event_type == "fill"
    assert lines(out.posting.entries[0]) == [
        ("position", "SEK", "1000.00", "10"),
        ("commissions", "SEK", "5.00", None),
        ("cash", "SEK", "-1005.00", None),
    ]
    assert out.position == PositionState(D(10), D("1000.00"))
    p = out.posting.event.payload
    assert (p["side"], p["notional"], p["commission"], p["price"]) == (
        "buy",
        "1000.00",
        "5.00",
        "100",
    )
    assert p["position_after"] == {"quantity": "10", "cost_basis": "1000.00"}


def test_eur_buy_with_conversion_fee_and_rounding_line() -> None:
    # rate 11.2345: position 100.02 -> 1123.67 (1123.67469), commissions 0.35 -> 3.93,
    # cash -100.37 -> -1127.61 (1127.606765); SEK sum -0.01, so rounding +0.01.
    # conversion: sell 1130.00 SEK, buy 100.37 EUR: d = 1130.00 - 1127.61 = 2.39 to fx_result,
    # fee 9.00 joins cash SEK (-1139.00); fx_exchange SEK nets 1130.00 - 2.39 = 1127.61.
    out = fill(
        quantity=D(7),
        notional=D("100.02"),
        commission=D("0.35"),
        currency="EUR",
        fx_rate_sek=D("11.2345"),
        conversion=Conversion(D("1130.00"), D("100.37"), D("9.00")),
    )
    e1, e2 = out.posting.entries
    assert [(ln.account.kind, str(ln.amount_sek)) for ln in e1.lines] == [
        ("position", "1123.67"),
        ("commissions", "3.93"),
        ("cash", "-1127.61"),
        ("rounding", "0.01"),
    ]
    got = {(ln.account.kind, ln.currency): str(ln.amount) for ln in e2.lines}
    assert got == {
        ("cash", "SEK"): "-1139.00",
        ("fx_exchange", "SEK"): "1127.61",
        ("fx_exchange", "EUR"): "-100.37",
        ("cash", "EUR"): "100.37",
        ("fx_result", "SEK"): "2.39",
        ("fx_costs", "SEK"): "9.00",
    }
    conv = out.posting.event.payload["conversion"]
    assert (conv["fee_sek"], conv["fx_result_sek"]) == ("9.00", "2.39")


def test_sell_conversion_reverses_the_buy() -> None:
    # sell 3 for 90.00 EUR at 10: convert 90.00 EUR to 905.00 SEK; d = 900.00 - 905.00 = -5.00
    out = fill(
        side="sell",
        position=PositionState(D(3), D("60.00")),
        notional=D("90"),
        currency="EUR",
        fx_rate_sek=D(10),
        conversion=Conversion(D("905.00"), D("90.00")),
    )
    got = {(ln.account.kind, ln.currency): str(ln.amount) for ln in out.posting.entries[1].lines}
    assert got[("cash", "EUR")] == "-90.00" and got[("cash", "SEK")] == "905.00"
    assert got[("fx_result", "SEK")] == "-5.00"


def test_partial_sell_at_gain_uses_average_cost() -> None:
    # held 3 for 1000.00; sell 1 at 400.00, commission 2.00: B = round2(1000.00 / 3) = 333.33
    # position -333.33 (q-1), cash +398.00, commissions +2.00, realized -(400.00 - 333.33)
    out = fill(
        side="sell",
        position=PositionState(D(3), D("1000.00")),
        quantity=D(1),
        notional=D("400"),
        commission=D("2"),
    )
    assert lines(out.posting.entries[0]) == [
        ("position", "SEK", "-333.33", "-1"),
        ("cash", "SEK", "398.00", None),
        ("commissions", "SEK", "2.00", None),
        ("realized_pnl", "SEK", "-66.67", None),
    ]
    assert out.position == PositionState(D(2), D("666.67"))


def test_full_sell_at_loss_removes_whole_basis_and_skips_zero_commission() -> None:
    # held 3 for 1000.00; sell 3 at 900.00: realized -(900.00 - 1000.00) = +100.00 (loss)
    out = fill(side="sell", position=PositionState(D(3), D("1000.00")), notional=D("900"))
    assert lines(out.posting.entries[0]) == [
        ("position", "SEK", "-1000.00", "-3"),
        ("cash", "SEK", "900.00", None),
        ("realized_pnl", "SEK", "100.00", None),
    ]
    assert out.position == EMPTY


def test_buy_adds_to_existing_position() -> None:
    out = fill(position=PositionState(D(3), D("1000.00")), notional=D("30.50"))
    assert out.position == PositionState(D(6), D("1030.50"))


def test_sell_without_gain_or_loss_has_no_pnl_line() -> None:
    out = fill(side="sell", position=PositionState(D(3), D("30.00")), notional=D("30"))
    assert [ln.account.kind for ln in out.posting.entries[0].lines] == ["position", "cash"]


@pytest.mark.parametrize(
    ("kw", "msg"),
    [
        ({"side": "sell", "quantity": D(4), "position": PositionState(D(3), D(30))}, "only 3"),
        ({"side": "sell"}, "only 0"),
        ({"quantity": D(0)}, "positive"),
        ({"quantity": D(-1)}, "positive"),
        ({"quantity": D("0.000000001")}, "8 decimals"),
        ({"quantity": D("NaN")}, "not finite"),
        ({"quantity": D("Infinity")}, "not finite"),
        ({"price": D(0)}, "price"),
        ({"price": D(11)}, "differs from price"),
        ({"notional": D(0)}, "positive"),
        ({"commission": D(-1)}, ">= 0"),
        ({"side": "hold"}, "side"),
        ({"conversion": Conversion(D(10), D(1))}, "SEK instrument"),
        ({"currency": "EUR"}, "no fx rate"),
    ],
)
def test_fill_rejections(kw: dict[str, Any], msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        fill(**kw)


def test_position_state_is_strict() -> None:
    for q, b in [
        ("-1", "0"),
        ("1", "0"),
        ("0", "1"),
        ("1", "-1"),
        ("NaN", "0"),
        ("1.123456789", "1"),
    ]:
        with pytest.raises(ValueError):
            PositionState(D(q), D(b))


def split(**kw: Any) -> Any:
    args: dict[str, Any] = {
        "trader_id": "t1",
        "instrument_id": 7,
        "numerator": 2,
        "denominator": 1,
        "currency": "SEK",
        "fx_rate_sek": None,
        "position": PositionState(D(3), D("100.00")),
        "day": DAY,
        "source": "ibkr",
    }
    return post_split(**{**args, **kw})


def test_two_for_one_split() -> None:
    # 3 -> 6 shares, basis 100.00 unchanged: close old lot (-100.00, q-3), open new (+100.00, q+6)
    out = split()
    assert out.posting.event.event_type == "split"
    assert len(out.posting.entries) == 1
    assert lines(out.posting.entries[0]) == [
        ("position", "SEK", "-100.00", "-3"),
        ("position", "SEK", "100.00", "6"),
    ]
    assert out.position == PositionState(D(6), D("100.00"))
    p = out.posting.event.payload
    assert (p["quantity_before"], p["quantity_after"], p["fraction"]) == ("3", "6", "0")
    assert p["cash_in_lieu"] is None


def test_reverse_split_with_cash_in_lieu() -> None:
    # 25 shares, basis 500.00, 1:10 -> 2.5: W = 2, F = 0.5, B_f = round2(500 * 0.5 / 2.5) = 100
    # entry 2: position -100.00 (q-0.5), cash +60.00, realized -(60.00 - 100.00) = +40.00
    out = split(
        numerator=1,
        denominator=10,
        position=PositionState(D(25), D("500.00")),
        cash_in_lieu=D("60"),
    )
    e1, e2 = out.posting.entries
    assert lines(e1) == [
        ("position", "SEK", "-500.00", "-25"),
        ("position", "SEK", "500.00", "2.5"),
    ]
    assert lines(e2) == [
        ("position", "SEK", "-100.00", "-0.5"),
        ("cash", "SEK", "60.00", None),
        ("realized_pnl", "SEK", "40.00", None),
    ]
    assert out.position == PositionState(D(2), D("400.00"))
    assert out.posting.event.payload["fraction"] == "0.5"


def test_reverse_split_selling_everything_in_lieu() -> None:
    out = split(
        numerator=1, denominator=10, position=PositionState(D(5), D("50.00")), cash_in_lieu=D(8)
    )
    assert out.position == EMPTY
    assert lines(out.posting.entries[1])[0] == ("position", "SEK", "-50.00", "-0.5")


def test_foreign_split_values_at_one_rate() -> None:
    out = split(currency="EUR", fx_rate_sek=D("11.2345"), position=PositionState(D(3), D("100.02")))
    assert [str(ln.amount_sek) for ln in out.posting.entries[0].lines] == ["-1123.67", "1123.67"]


@pytest.mark.parametrize(
    ("kw", "msg"),
    [
        ({"numerator": 0}, "ratio"),
        ({"denominator": -1}, "ratio"),
        ({"numerator": 3, "denominator": 3}, "ratio"),
        ({"numerator": 1.5}, "ratio"),
        ({"position": EMPTY}, "empty"),
        ({"numerator": 1, "denominator": 2}, "required"),  # 1.5 shares, no cash in lieu
        ({"cash_in_lieu": D(5)}, "required"),  # no fraction
        ({"numerator": 1, "denominator": 7}, "exact"),
        ({"numerator": 1, "denominator": 2, "cash_in_lieu": D(0)}, "positive"),
        (
            {"position": PositionState(D("0.00000001"), D(1)), "numerator": 1, "denominator": 2},
            "exact",
        ),
    ],
)
def test_split_rejections(kw: dict[str, Any], msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        split(**kw)


def test_conversion_must_match_notional_and_commission() -> None:
    base: dict[str, Any] = {"currency": "EUR", "fx_rate_sek": D(10), "commission": D(1)}
    with pytest.raises(ValueError, match=r"must be 31\.00"):
        fill(conversion=Conversion(D(300), D(30)), **base)
    with pytest.raises(ValueError, match=r"must be 29\.00"):
        fill(
            side="sell",
            position=PositionState(D(3), D(20)),
            conversion=Conversion(D(300), D(30)),
            **base,
        )


def test_conversion_fee_rounding_to_zero_is_rejected() -> None:
    with pytest.raises(ValueError, match="fx fee must be positive"):
        fill(currency="EUR", fx_rate_sek=D(10), conversion=Conversion(D(300), D(30), D("0.004")))


def test_buy_conversion_without_fee() -> None:
    out = fill(currency="EUR", fx_rate_sek=D(10), conversion=Conversion(D(300), D(30)))
    kinds = [ln.account.kind for ln in out.posting.entries[1].lines]
    assert "fx_costs" not in kinds and "fee_sek" not in out.posting.event.payload["conversion"]


def test_foreign_sell_with_rounding_line() -> None:
    # rate 11.2345; held 7 for 100.02, sell all at 120.55, commission 0.35
    # position -100.02 -> -1123.67; cash +120.20 -> 1350.39 (1350.3869); commissions 0.35 -> 3.93;
    # realized -(120.55 - 100.02) = -20.53 -> -230.64 (230.644285); SEK sum +0.01 -> rounding -0.01
    out = fill(
        side="sell",
        position=PositionState(D(7), D("100.02")),
        quantity=D(7),
        notional=D("120.55"),
        commission=D("0.35"),
        currency="EUR",
        fx_rate_sek=D("11.2345"),
    )
    assert [(ln.account.kind, str(ln.amount_sek)) for ln in out.posting.entries[0].lines] == [
        ("position", "-1123.67"),
        ("cash", "1350.39"),
        ("commissions", "3.93"),
        ("realized_pnl", "-230.64"),
        ("rounding", "-0.01"),
    ]


def test_chained_average_cost() -> None:
    # buy 3 for 100.00, buy 3 more for 50.00 -> 6 for 150.00; sell 2: B = round2(150 * 2/6) = 50.00
    # -> 4 for 100.00; buy 1 for 25.50 -> 5 for 125.50
    p = fill(quantity=D(3), notional=D(100)).position
    p = fill(position=p, quantity=D(3), notional=D(50)).position
    assert p == PositionState(D(6), D("150.00"))
    p = fill(side="sell", position=p, quantity=D(2), notional=D(70)).position
    assert p == PositionState(D(4), D("100.00"))
    p = fill(position=p, quantity=D(1), notional=D("25.50")).position
    assert p == PositionState(D(5), D("125.50"))


def test_partial_removal_leaving_zero_basis_is_rejected() -> None:
    with pytest.raises(ValueError, match="zero basis on 1 shares"):
        fill(side="sell", position=PositionState(D(3), D("0.01")), quantity=D(2), notional=D(5))


def test_sek_rate_none_or_one_accepted_other_rejected() -> None:
    assert fill(fx_rate_sek=D(1)).posting.event.payload["fx_rate_sek"] == "1"
    assert split(fx_rate_sek=D(1)).posting.event.payload["fx_rate_sek"] == "1"
    with pytest.raises(ValueError, match="SEK takes no fx rate"):
        fill(fx_rate_sek=D(2))
    with pytest.raises(ValueError, match="SEK takes no fx rate"):
        split(fx_rate_sek=D(2))


def test_split_ratio_errors_and_bools() -> None:
    for n, d in [(1, 1), (2, 2), (True, 2), (2, True)]:
        with pytest.raises(ValueError, match="bad split ratio"):
            split(numerator=n, denominator=d)


def test_split_with_fractional_holding() -> None:
    p = PositionState(D("2.5"), D("100.00"))
    out = split(position=p)  # 2.5 x 2/1 = 5, no fraction, no cash in lieu needed
    assert out.position == PositionState(D(5), D("100.00"))
    assert out.posting.event.payload["quantity_before"] == "2.5"
    with pytest.raises(ValueError, match="required"):
        split(position=p, numerator=1, denominator=2)  # 1.25 shares left
