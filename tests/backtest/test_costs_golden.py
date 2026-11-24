"""Golden cases for the backtest cost model (spec defined by finance review)."""

from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tradingbot.backtest.costs import (
    CostConfig,
    FillCosts,
    NoProceedsError,
    fill_costs,
    fx_conversion,
    load_cost_config,
)
from tradingbot.domain.side import Side

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = ROOT / "config" / "costs.yaml"


def config_dict(bps: str = "0", zero: bool = False) -> dict[str, Any]:
    if zero:
        return {
            "commission": {
                "XSTO": {"currency": "SEK", "rate": "0", "minimum": "0"},
                "XETR": {"currency": "EUR", "rate": "0", "minimum": "0"},
            },
            "slippage": {"default_bps": "0"},
            "fx": {"rate": "0", "minimum_sek": "0"},
        }
    return {
        "commission": {
            "XSTO": {"currency": "SEK", "rate": "0.0005", "minimum": "10.00"},
            "XETR": {"currency": "EUR", "rate": "0.0005", "minimum": "3.00", "max_rate": "0.01"},
        },
        "slippage": {"default_bps": bps},
        "fx": {"rate": "0.00002", "minimum_sek": "20.00"},
    }


def cfg(bps: str = "0", zero: bool = False) -> CostConfig:
    return CostConfig.model_validate(config_dict(bps, zero))


def fc(side: Any, qty: Any, price: Any, mic: str, ccy: str, fx: Any, c: CostConfig) -> FillCosts:
    return fill_costs(
        side, quantity=qty, ref_price=price, mic=mic, currency=ccy, fx_rate_sek=fx, cfg=c
    )


def sto(side: Side, qty: int, price: str, bps: str = "0") -> FillCosts:
    return fc(side, qty, D(price), "XSTO", "SEK", D(1), cfg(bps))


def xetr(side: Side, qty: int, price: str, fx: str, zero: bool = False) -> FillCosts:
    return fc(side, qty, D(price), "XETR", "EUR", D(fx), cfg(zero=zero))


def test_case_1_basic_sek_buy() -> None:
    c = sto(Side.BUY, 100, "250.00")
    assert (c.notional, c.commission, c.fx_fee) == (D("25000.00"), D("12.50"), D("0.00"))
    assert c.commission_currency == "SEK"
    assert c.net_sek == D("-25012.50")
    assert dict(c.net_cash) == {"SEK": D("-25012.50")}


def test_case_2_minimum_binds() -> None:
    c = sto(Side.BUY, 10, "150.00")
    assert (c.notional, c.commission, c.net_sek) == (D("1500.00"), D("10.00"), D("-1510.00"))


def test_case_3_half_up_commission() -> None:
    c = sto(Side.BUY, 100, "250.10")
    assert (c.notional, c.commission, c.net_sek) == (D("25010.00"), D("12.51"), D("-25022.51"))


def test_case_4_buy_slippage() -> None:
    c = sto(Side.BUY, 100, "250.00", bps="10")
    assert c.fill_price == D("250.2500")
    assert (c.notional, c.slippage_cost, c.commission) == (D("25025.00"), D("25.00"), D("12.51"))
    assert c.net_sek == D("-25037.51")


def test_case_5_sell_slippage() -> None:
    c = sto(Side.SELL, 100, "250.00", bps="10")
    assert c.fill_price == D("249.7500")
    assert (c.notional, c.slippage_cost, c.commission) == (D("24975.00"), D("25.00"), D("12.49"))
    assert c.net_sek == D("24962.51")


def test_case_6_fill_price_not_quantized() -> None:
    c = sto(Side.BUY, 3, "33.33", bps="7")
    assert c.fill_price == D("33.353331")
    assert str(c.fill_price) == "33.353331"
    assert (c.notional, c.ref_notional, c.slippage_cost) == (D("100.06"), D("99.99"), D("0.07"))
    assert (c.commission, c.net_sek) == (D("10.00"), D("-110.06"))


def test_case_7_cap_overrides_minimum() -> None:
    c = xetr(Side.BUY, 10, "2.00", "11.5000")
    assert (c.notional, c.commission, c.converted_ccy) == (D("20.00"), D("0.20"), D("20.20"))
    assert c.commission_currency == "EUR"
    assert (c.sek_equiv, c.fx_fee) == (D("232.30"), D("20.00"))
    assert dict(c.net_cash) == {"EUR": D("0.00"), "SEK": D("-252.30")}


def test_case_8_eur_buy() -> None:
    c = xetr(Side.BUY, 20, "100.00", "11.2345")
    assert (c.notional, c.commission, c.converted_ccy) == (D("2000.00"), D("3.00"), D("2003.00"))
    assert (c.sek_equiv, c.fx_fee, c.net_sek) == (D("22502.70"), D("20.00"), D("-22522.70"))


def test_case_9_eur_sell_percent_fx_fee() -> None:
    c = xetr(Side.SELL, 1000, "120.00", "11.5000")
    assert (c.notional, c.commission) == (D("120000.00"), D("60.00"))
    assert (c.converted_ccy, c.sek_equiv) == (D("119940.00"), D("1379310.00"))
    assert (c.fx_fee, c.net_sek) == (D("27.59"), D("1379282.41"))
    assert c.net_cash["EUR"] == D("0.00")


def test_case_10_zero_cost() -> None:
    c = xetr(Side.BUY, 7, "13.37", "11.0000", zero=True)
    assert (c.notional, c.commission) == (D("93.59"), D("0.00"))
    assert (c.sek_equiv, c.fx_fee, c.net_sek) == (D("1029.49"), D("0.00"), D("-1029.49"))


def test_case_11_sek_rounding_half_up() -> None:
    c = xetr(Side.BUY, 1, "1.00", "10.0050", zero=True)
    assert (c.sek_equiv, c.net_sek) == (D("10.01"), D("-10.01"))


def test_case_12_sek_trade_needs_unit_rate() -> None:
    with pytest.raises(ValueError):
        fc(Side.BUY, 100, D("250.00"), "XSTO", "SEK", D("11.0"), cfg())


@pytest.mark.parametrize("qty", [0, -5, D("1.5"), True, 2.0])
def test_case_13_bad_quantity(qty: Any) -> None:
    with pytest.raises(ValueError):
        fc(Side.BUY, qty, D("10"), "XSTO", "SEK", D(1), cfg())


@pytest.mark.parametrize("price", [0, -1, D("NaN"), 1.5, D(0), D(-1), D("Infinity")])
def test_case_13_bad_ref_price(price: Any) -> None:
    with pytest.raises(ValueError):
        fc(Side.BUY, 1, price, "XSTO", "SEK", D(1), cfg())


@pytest.mark.parametrize("fx", [None, 0, -1, D(0), D(-1), 11.5])
def test_case_13_bad_fx_rate(fx: Any) -> None:
    with pytest.raises(ValueError):
        fc(Side.BUY, 1, D("10"), "XETR", "EUR", fx, cfg())


@pytest.mark.parametrize("side", ["BUY", "buy", 1, None])
def test_case_13_bad_side(side: Any) -> None:
    with pytest.raises(ValueError):
        fc(side, 1, D("10"), "XSTO", "SEK", D(1), cfg())


def test_case_13_unknown_mic_without_default() -> None:
    with pytest.raises(ValueError):
        fc(Side.BUY, 1, D("10"), "XNYS", "USD", D("10"), cfg())


def test_currency_must_match_mic_rule() -> None:
    with pytest.raises(ValueError):
        fc(Side.BUY, 1, D("10"), "XETR", "USD", D("10"), cfg())


def test_decimal_integer_quantity_accepted() -> None:
    c = fc(Side.BUY, D(100), D("250.00"), "XSTO", "SEK", D(1), cfg())
    assert c.notional == D("25000.00")


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("commission", "XSTO", "rate"), "-0.0001"),
        (("commission", "XSTO", "rate"), "1"),
        (("commission", "XSTO", "minimum"), "-1"),
        (("commission", "XETR", "max_rate"), "0"),
        (("slippage", "default_bps"), "-1"),
        (("slippage", "default_bps"), "10000"),
        (("commission", "XSTO", "rate"), 0.0005),
        (("fx", "minimum_sek"), 20.0),
        (("commission", "XSTO", "surprise"), "1"),
        (("fx", "surprise"), "1"),
    ],
)
def test_case_14_bad_config(path: tuple[str, ...], value: Any) -> None:
    data = config_dict()
    node = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(ValidationError):
        CostConfig.model_validate(data)


def test_case_14_slippage_mic_without_commission_rule() -> None:
    data = config_dict()
    data["slippage"]["per_mic"] = {"XNYS": "5"}
    with pytest.raises(ValidationError):
        CostConfig.model_validate(data)


def test_per_mic_slippage_overrides_default() -> None:
    data = config_dict(bps="50")
    data["slippage"]["per_mic"] = {"XSTO": "10"}
    c = fc(Side.BUY, 100, D("250.00"), "XSTO", "SEK", D(1), CostConfig.model_validate(data))
    assert c.fill_price == D("250.2500")


def test_fx_conversion_standalone() -> None:
    conv = fx_conversion(D("2003.00"), D("11.2345"), cfg().fx)
    assert (conv.sek_equiv, conv.fee) == (D("22502.70"), D("20.00"))
    with pytest.raises(ValueError):
        fx_conversion(D("-1"), D("11"), cfg().fx)


def test_shipped_default_config_loads() -> None:
    c = load_cost_config(SHIPPED)
    assert c.commission["XSTO"].rate == D("0.0005")
    assert c.commission["XSTO"].minimum == D("10")
    assert c.commission["XLON"].currency == "GBP"
    assert c.commission["XSWX"].minimum == D("10.00")
    assert set(c.commission) == {"XSTO", "XETR", "XAMS", "XPAR", "XLON", "XSWX"}
    assert c.slippage.default_bps == D("10")
    assert (c.fx.rate, c.fx.minimum_sek) == (D("0.00002"), D("20.00"))
    assert c.default_commission is None


def test_loader_parses_yaml_floats_exactly(tmp_path: Path) -> None:
    p = tmp_path / "c.yaml"
    p.write_text(
        "costs:\n  commission:\n    XSTO: {currency: SEK, rate: 0.0005, minimum: 10}\n"
        "  slippage: {default_bps: 0}\n  fx: {rate: 0.00002, minimum_sek: 20.00}\n",
        encoding="utf-8",
    )
    c = load_cost_config(p)
    assert str(c.fx.rate) == "0.00002"
    c2 = fc(Side.BUY, 100, D("250.00"), "XSTO", "SEK", D(1), c)
    assert c2.commission == D("12.50")


def test_fill_costs_is_unhashable_and_net_cash_read_only() -> None:
    c = sto(Side.BUY, 100, "250.00")
    with pytest.raises(TypeError):
        hash(c)
    with pytest.raises(TypeError):
        c.net_cash["SEK"] = D(0)  # type: ignore[index]


def test_sell_with_commission_above_notional_raises() -> None:
    data = config_dict()
    data["commission"]["XSTO"]["minimum"] = "100.00"
    with pytest.raises(NoProceedsError, match="no proceeds"):
        fc(Side.SELL, 1, D("50.00"), "XSTO", "SEK", D(1), CostConfig.model_validate(data))


def test_sell_net_sek_boundary_shipped_config() -> None:
    c = load_cost_config(SHIPPED)
    # 1.80 x 0.999 = 1.7982 -> 1.80, cap 0.02 -> 1.78 EUR -> 19.58 - 20.00 = -0.42 SEK
    with pytest.raises(NoProceedsError, match=r"no proceeds: net -0\.42 SEK"):
        fc(Side.SELL, 1, D("1.80"), "XETR", "EUR", D(11), c)
    # 1.85 x 0.999 = 1.84815 -> 1.85, cap 0.02 -> 1.83 EUR -> 20.13 - 20.00 = +0.13 SEK
    assert fc(Side.SELL, 1, D("1.85"), "XETR", "EUR", D(11), c).net_sek == D("0.13")
    # net exactly 0.00 raises: 2.00 x 10 - 20.00 with no commission
    data = config_dict()
    data["commission"]["XETR"]["max_rate"] = "0.001"
    free = CostConfig.model_validate(data)
    with pytest.raises(NoProceedsError, match=r"net 0\.00 SEK"):
        fc(Side.SELL, 1, D("2.00"), "XETR", "EUR", D(10), free)
    assert fc(Side.BUY, 1, D("2.00"), "XETR", "EUR", D(10), free).net_sek == D("-40.00")


def test_default_commission_applies_to_unknown_mic() -> None:
    data = config_dict()
    data["default_commission"] = {"currency": "USD", "rate": "0.001", "minimum": "1.00"}
    c = fc(Side.BUY, 10, D("100.00"), "XNYS", "USD", D("10"), CostConfig.model_validate(data))
    assert (c.commission, c.commission_currency) == (D("1.00"), "USD")
    assert (c.converted_ccy, c.sek_equiv, c.fx_fee) == (D("1001.00"), D("10010.00"), D("20.00"))
    with pytest.raises(ValueError):
        fc(Side.BUY, 1, D("10"), "XNYS", "CAD", D("8"), CostConfig.model_validate(data))


def test_load_cost_config_errors_name_only_basename(tmp_path: Path) -> None:
    from tradingbot.backtest.costs import CostConfigError, load_cost_config

    bad = tmp_path / "c.yaml"
    bad.write_text("costs: [\n", encoding="utf-8")
    for p in (bad, tmp_path / "missing.yaml"):
        with pytest.raises(CostConfigError) as ei:
            load_cost_config(p)
        assert p.name in str(ei.value)
        assert str(tmp_path) not in str(ei.value)
