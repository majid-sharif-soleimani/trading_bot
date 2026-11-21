from datetime import date
from decimal import Decimal

import pytest

from tradingbot.domain.market import Bar, FxRate, Instrument

D = Decimal


def bar(**kw: object) -> Bar:
    base: dict[str, object] = {
        "day": date(2024, 1, 2),
        "open": D("10"),
        "high": D("12"),
        "low": D("9"),
        "close": D("11"),
        "adj_close": D("10.5"),
        "volume": 100,
    }
    return Bar(**{**base, **kw})  # type: ignore[arg-type]


def test_valid_instrument() -> None:
    inst = Instrument("VOLV-B.ST", "SE0000115446", "XSTO", "SEK")
    assert inst.currency == "SEK"
    assert Instrument("AAPL", "US0378331005", "XNAS", "USD").isin == "US0378331005"


@pytest.mark.parametrize(
    "isin",
    ["US0378331006", "US037833100", "us0378331005", "0S0378331005", "US037833100X", ""],
)
def test_invalid_isin(isin: str) -> None:
    with pytest.raises(ValueError):
        Instrument("X", isin, "XSTO", "SEK")


@pytest.mark.parametrize("currency", ["sek", "SE", "SEKK", "S3K"])
def test_invalid_currency(currency: str) -> None:
    with pytest.raises(ValueError):
        Instrument("X", "US0378331005", "XSTO", currency)


@pytest.mark.parametrize("mic", ["xsto", "XST", "XSTOO", "XS-O"])
def test_invalid_exchange(mic: str) -> None:
    with pytest.raises(ValueError):
        Instrument("X", "US0378331005", mic, "SEK")


def test_empty_symbol() -> None:
    with pytest.raises(ValueError):
        Instrument(" ", "US0378331005", "XSTO", "SEK")


def test_valid_bar() -> None:
    assert bar().close == D("11")


@pytest.mark.parametrize(
    "kw",
    [
        {"open": D("0")},
        {"adj_close": D("-1")},
        {"low": D("13")},
        {"open": D("13")},
        {"close": D("8")},
        {"volume": -1},
    ],
)
def test_invalid_bar(kw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        bar(**kw)


def test_fx_rate() -> None:
    assert FxRate("EUR", "SEK", date(2024, 1, 2), D("11.1234")).rate == D("11.1234")
    with pytest.raises(ValueError):
        FxRate("EUR", "EUR", date(2024, 1, 2), D("1"))
    with pytest.raises(ValueError):
        FxRate("EUR", "SEK", date(2024, 1, 2), D("0"))
    with pytest.raises(ValueError):
        FxRate("eur", "SEK", date(2024, 1, 2), D("1"))
