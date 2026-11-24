from decimal import Context, localcontext
from decimal import Decimal as D

import pytest

from tradingbot.coordinator import TraderPart, split_internal, split_market
from tradingbot.domain.side import Side


def rows(parts: tuple[TraderPart, ...]) -> list[tuple[str, str, str, str, str, str, str | None]]:
    return [
        (p.trader_id, p.side.value, str(p.notional), str(p.commission), str(p.foreign),
         str(p.sek), None if p.fx_fee_sek is None else str(p.fx_fee_sek))
        for p in parts
    ]  # fmt: skip


def test_market_buy_eur_golden() -> None:
    # 3 shares over a 2, b 1. N 100.00 -> 66.67/33.33, K 1.00 -> 0.67/0.33, F 20.00 ->
    # 13.33/6.67, C 67.34/33.66 of 101.00, S 1111.11 -> 740.8145/370.2955 -> 740.81/370.30
    parts = split_market(
        Side.BUY, {"a": D(2), "b": D(1)}, notional=D("100.00"), commission=D("1.00"),
        sek_equiv=D("1111.11"), fx_fee_sek=D("20.00"), currency="EUR",
    )  # fmt: skip
    assert rows(parts) == [
        ("a", "BUY", "66.67", "0.67", "67.34", "740.81", "13.33"),
        ("b", "BUY", "33.33", "0.33", "33.66", "370.30", "6.67"),
    ]


def test_market_sell_sek_golden() -> None:
    parts = split_market(
        Side.SELL, {"b": D(1), "a": D(1)}, notional=D("100.01"), commission=D("1.01"),
        sek_equiv=D("99.00"), fx_fee_sek=D("0.00"), currency="SEK",
    )  # fmt: skip
    # ties go to a: N 50.01/50.00, K 0.51/0.50, C 49.50/49.50
    assert rows(parts) == [
        ("a", "SELL", "50.01", "0.51", "49.50", "49.50", None),
        ("b", "SELL", "50.00", "0.50", "49.50", "49.50", None),
    ]


def test_zero_fee_part_is_none() -> None:
    parts = split_market(
        Side.BUY, {"a": D(1), "b": D(1)}, notional=D(20), commission=D(0), sek_equiv=D(200),
        fx_fee_sek=D("0.01"), currency="EUR",
    )  # fmt: skip
    assert [p.fx_fee_sek for p in parts] == [D("0.01"), None]


def test_internal_golden() -> None:
    # X = 3 at 33.335 = 100.005 -> 100.01 EUR, x 11.11 = 1111.1111 -> 1111.11 SEK
    parts = split_internal(
        {"a": D(2), "b": D(1)}, {"c": D(3)}, open_price=D("33.335"), fx_rate_sek=D("11.11"),
        currency="EUR",
    )  # fmt: skip
    assert rows(parts) == [
        ("a", "BUY", "66.67", "0.00", "66.67", "740.70", None),
        ("b", "BUY", "33.34", "0.00", "33.34", "370.41", None),
        ("c", "SELL", "100.01", "0.00", "100.01", "1111.11", None),
    ]


def test_split_ignores_the_caller_context() -> None:
    with localcontext(Context(prec=3)):
        (p,) = split_internal(
            {"a": D(3)}, {"c": D(3)}, open_price=D("33.335"), fx_rate_sek=D("11.11"), currency="EUR"
        )[:1]
    assert (p.notional, p.sek) == (D("100.01"), D("1111.11"))
    with localcontext(Context(prec=3)):
        (m,) = split_market(
            Side.BUY, {"a": D(3)}, notional=D("100.01"), commission=D("1.00"),
            sek_equiv=D("1111.11"), fx_fee_sek=D("20.00"), currency="EUR",
        )  # fmt: skip
    assert (m.foreign, m.sek) == (D("101.01"), D("1111.11"))


def test_internal_sek() -> None:
    parts = split_internal(
        {"a": D(3)}, {"c": D(1), "d": D(2)}, open_price=D("10"), fx_rate_sek=D(1), currency="SEK"
    )
    assert [(p.trader_id, p.sek) for p in parts] == [("a", D(30)), ("c", D(10)), ("d", D(20))]
    assert all(p.sek == p.foreign == p.notional for p in parts)


def test_errors() -> None:
    def market(q: dict[str, D], n: str, k: str, s: str, f: str = "0", ccy: str = "EUR") -> None:
        split_market(Side.SELL, q, notional=D(n), commission=D(k), sek_equiv=D(s),
                     fx_fee_sek=D(f), currency=ccy)  # fmt: skip

    one = {"a": D(1)}
    with pytest.raises(ValueError, match="nothing"):
        market({}, "1", "0", "1")
    with pytest.raises(ValueError, match="whole number"):
        market({"a": D("0.5")}, "1", "0", "1")
    with pytest.raises(ValueError, match="cents"):
        market(one, "1.001", "0", "1")
    with pytest.raises(ValueError, match="no amount left for a"):
        market(one, "1", "1", "1")
    with pytest.raises(ValueError, match="no amount left for b"):
        market({"a": D(1), "b": D(1)}, "0.01", "0", "0.10")
    with pytest.raises(ValueError, match="no SEK amount"):
        market(one, "0.01", "0", "0")
    with pytest.raises(ValueError, match="SEK fill"):
        market(one, "10", "1", "9", "1", "SEK")
    with pytest.raises(ValueError, match="SEK fill"):
        market(one, "10", "1", "10", "0", "SEK")
    with pytest.raises(ValueError, match="differ"):
        split_internal(one, {"b": D(2)}, open_price=D(1), fx_rate_sek=D(1), currency="SEK")
    with pytest.raises(ValueError, match="for SEK"):
        split_internal(one, {"b": D(1)}, open_price=D(1), fx_rate_sek=D(2), currency="SEK")
    with pytest.raises(ValueError, match="open_price"):
        split_internal(one, {"b": D(1)}, open_price=D(0), fx_rate_sek=D(1), currency="SEK")
