import urllib.error
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tradingbot.data import riksbank
from tradingbot.data.riksbank import RiksbankFxSource
from tradingbot.data.sources import FxSourceError

FIXTURES = Path(__file__).parent / "fixtures"
START, END = date(2024, 6, 17), date(2024, 6, 25)


def source(data: bytes, urls: list[str] | None = None) -> RiksbankFxSource:
    def fetch(url: str) -> bytes:
        if urls is not None:
            urls.append(url)
        return data

    return RiksbankFxSource(fetch)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_range_with_weekend_and_midsummer() -> None:
    urls: list[str] = []
    rates = source(fixture("riksbank_eur_midsummer.json"), urls).daily_rates(
        "EUR", "SEK", START, END
    )
    assert urls == ["https://api.riksbank.se/swea/v1/Observations/SEKEURPMI/2024-06-17/2024-06-25"]
    assert [r.day for r in rates] == [
        date(2024, 6, 17),
        date(2024, 6, 18),
        date(2024, 6, 19),
        date(2024, 6, 20),
        date(2024, 6, 24),
        date(2024, 6, 25),
    ]
    assert rates[0].rate == Decimal("11.1111")
    assert all(isinstance(r.rate, Decimal) and r.base == "EUR" for r in rates)


def test_usd_series_url() -> None:
    urls: list[str] = []
    source(b"[]", urls).daily_rates("USD", "SEK", START, END)
    assert urls[0].endswith("/SEKUSDPMI/2024-06-17/2024-06-25")


@pytest.mark.parametrize("data", [b"", b"  \n", fixture("riksbank_empty.json")])
def test_empty_response(data: bytes) -> None:
    assert source(data).daily_rates("EUR", "SEK", START, END) == []


def test_unsupported_pair() -> None:
    with pytest.raises(FxSourceError):
        source(b"[]").daily_rates("GBP", "SEK", START, END)
    with pytest.raises(FxSourceError):
        source(b"[]").daily_rates("SEK", "EUR", START, END)


@pytest.mark.parametrize(
    "data",
    [
        fixture("riksbank_malformed.json"),
        b"not json",
        b'{"date": "2024-06-17"}',
        b'[{"date": "2024-06-17", "value": 0}]',
        b'[{"date": "2024-06-17", "value": -1.5}]',
        b'[{"date": "2024-06-17", "value": "11.1"}]',
        b'[{"date": "17/06/2024", "value": 11.1}]',
        b'[{"value": 11.1}]',
        b'[{"date": "2024-06-16", "value": 11.1}]',  # before range
        b'[{"date": "2024-06-26", "value": 11.1}]',  # after range
        b'[{"date": "2024-06-18", "value": 11.1}, {"date": "2024-06-17", "value": 11.2}]',
        b'[{"date": "2024-06-18", "value": 11.1}, {"date": "2024-06-18", "value": 11.2}]',
    ],
)
def test_malformed_rejected(data: bytes) -> None:
    with pytest.raises(FxSourceError):
        source(data).daily_rates("EUR", "SEK", START, END)


def test_fetch_error_propagates() -> None:
    def fetch(url: str) -> bytes:
        raise FxSourceError("HTTP 429")

    with pytest.raises(FxSourceError, match="429"):
        RiksbankFxSource(fetch).daily_rates("EUR", "SEK", START, END)


def test_urllib_fetch_maps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def http_error(*a: object, **k: object) -> None:
        raise urllib.error.HTTPError("u", 429, "slow", None, None)  # type: ignore[arg-type]

    monkeypatch.setattr(riksbank.urllib.request, "urlopen", http_error)
    with pytest.raises(FxSourceError, match="429"):
        riksbank.urllib_fetch("https://example.invalid/")

    def url_error(*a: object, **k: object) -> None:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(riksbank.urllib.request, "urlopen", url_error)
    with pytest.raises(FxSourceError, match="network"):
        riksbank.urllib_fetch("https://example.invalid/")


def test_start_after_end() -> None:
    with pytest.raises(ValueError):
        source(b"[]").daily_rates("EUR", "SEK", END, START)
