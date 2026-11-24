from decimal import Decimal as D

import pytest
from engine_helpers import AAA, BBB, cost_config

from tradingbot.backtest.sim_broker import SimBroker
from tradingbot.domain.side import Side


def broker(cash: str = "100000") -> SimBroker:
    return SimBroker({"AAA": AAA, "BBB": BBB}, cost_config(), D(cash))


def buy(b: SimBroker, sym: str, qty: int, price: str, fx: str = "1"):  # type: ignore[no-untyped-def]
    return b.execute_order(sym, Side.BUY, D(qty), open_price=D(price), fx_rate=D(fx))


def test_buy_and_sell_update_cash_and_positions() -> None:
    b = broker()
    out = buy(b, "AAA", 100, "250")  # 25 000 + commission 12.50
    assert out.costs is not None and not out.reduced
    assert b.cash["SEK"] == D("74987.50") and b.positions == {"AAA": D(100)}
    b.execute_order("AAA", Side.SELL, D(100), open_price=D("250"), fx_rate=D(1))
    assert b.cash["SEK"] == D("99975.00") and b.positions == {}


def test_buy_is_reduced_to_cash_and_skipped_at_zero() -> None:
    b = broker("1000")
    out = buy(b, "AAA", 50, "100")  # 9 shares: 900 + 10.00 min commission <= 1000
    assert out.costs is not None and out.costs.quantity == D(9) and out.reduced
    assert b.cash["SEK"] == D("90.00")
    skipped = buy(b, "AAA", 5, "100")
    assert skipped.costs is None and b.cash["SEK"] == D("90.00")


def test_oversell_raises() -> None:
    b = broker()
    buy(b, "AAA", 10, "100")
    with pytest.raises(ValueError, match="oversell"):
        b.execute_order("AAA", Side.SELL, D(99), open_price=D(100), fx_rate=D(1))


def test_sell_with_commission_above_notional_is_skipped() -> None:
    b = broker()
    buy(b, "AAA", 1, "100")
    out = b.execute_order("AAA", Side.SELL, D(1), open_price=D(5), fx_rate=D(1))  # min fee 10 > 5
    assert out.costs is None and out.skip == "no_proceeds" and b.positions == {"AAA": D(1)}


def test_dividend_credited_in_instrument_currency_half_up() -> None:
    b = broker()
    buy(b, "BBB", 10, "50", "10")
    assert b.apply_dividend("BBB", D("0.1255")) == D("1.26")  # 10 * 0.1255 = 1.255 -> 1.26
    assert b.cash["EUR"] == D("1.26")
    assert b.apply_dividend("AAA", D("5")) == D(0)  # no holding, no credit


def test_split_with_fractional_cash_out() -> None:
    b = broker()
    buy(b, "AAA", 5, "100")
    # 5 shares * 1.5 = 7.5 -> 7 shares + 0.5 cashed out at previous close / ratio:
    # 0.5 * 90 / 1.5 = 30.00
    cash_before = b.cash["SEK"]
    res = b.apply_split("AAA", D("1.5"), D("90"))
    assert (res.quantity_before, res.quantity_after, res.cash_credit) == (D(5), D(7), D("30.00"))
    assert b.positions == {"AAA": D(7)} and b.cash["SEK"] == cash_before + D("30.00")


def test_split_by_trader_lots_floors_each_lot() -> None:
    b = broker()
    buy(b, "AAA", 8, "100")
    cash_before = b.cash["SEK"]
    # 5 -> 7 + 0.5 (30.00), 3 -> 4 + 0.5 (30.00); one lot of 8 would give 12 and no cash.
    res = b.apply_split_lots("AAA", D("1.5"), D("90"), {"a": D(5), "b": D(3)})
    assert {t: (r.quantity_after, r.cash_credit) for t, r in res.items()} == {
        "a": (D(7), D("30.00")),
        "b": (D(4), D("30.00")),
    }
    assert b.positions == {"AAA": D(11)} and b.cash["SEK"] == cash_before + D("60.00")
    with pytest.raises(ValueError, match="lots do not sum"):
        b.apply_split_lots("AAA", D(2), D("90"), {"a": D(5)})


def test_market_value_uses_closes_and_fx() -> None:
    b = broker()
    buy(b, "BBB", 10, "50", "10")
    sek = b.cash["SEK"]
    value = b.market_value({"BBB": D("60")}, lambda c: D(1) if c == "SEK" else D(11))
    assert value == sek + D(10) * D(60) * D(11)


def test_bad_initial_cash() -> None:
    with pytest.raises(ValueError):
        broker("0")
