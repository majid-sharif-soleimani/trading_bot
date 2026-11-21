import json
import urllib.error
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from tradingbot.data import yahoo
from tradingbot.data.sources import PriceSourceError
from tradingbot.data.yahoo import YahooPriceSource

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2021, 1, 1, tzinfo=UTC)


def source(name: str, urls: list[str] | None = None) -> YahooPriceSource:
    data = (FIXTURES / f"{name}.json").read_bytes()

    def fetch(url: str) -> bytes:
        if urls is not None:
            urls.append(url)
        return data

    return YahooPriceSource(fetch, now=lambda: NOW)


def test_split_makes_prices_raw_and_volume_unadjusted() -> None:
    bars = source("yahoo_aapl_split").daily_bars("AAPL", date(2020, 8, 1), date(2020, 9, 30))
    raw = json.loads((FIXTURES / "yahoo_aapl_split.json").read_text())
    r = raw["chart"]["result"][0]
    yq = r["indicators"]["quote"][0]
    yadj = r["indicators"]["adjclose"][0]["adjclose"]
    assert [b.day for b in bars] == [date(2020, 8, 27), date(2020, 8, 28), date(2020, 8, 31)]
    before, after = bars[1], bars[2]
    assert before.close == Decimal("499.230000")
    assert before.close == Decimal(str(yq["close"][1])) * 4
    assert after.close == Decimal("129.04")
    assert before.open == Decimal(str(yq["open"][1])) * 4
    assert before.volume == yq["volume"][1] // 4
    assert after.volume == yq["volume"][2]
    for b, a in zip(bars, yadj, strict=True):
        assert b.adj_close == Decimal(str(a))
    # no artificial jump in adj_close across the split
    assert abs(after.adj_close / before.adj_close - 1) < Decimal("0.05")
    assert all(isinstance(b.close, Decimal) and isinstance(b.adj_close, Decimal) for b in bars)


def test_dividend_lowers_adj_close_before_ex_date_not_raw() -> None:
    bars = source("yahoo_dividend").daily_bars("X", date(2020, 11, 1), date(2020, 11, 30))
    assert bars[0].close == Decimal("101.5")
    assert bars[0].adj_close < bars[0].close
    assert bars[1].adj_close < bars[1].close
    assert bars[2].adj_close == bars[2].close == Decimal("103.0")


def test_null_rows_skipped() -> None:
    bars = source("yahoo_nulls").daily_bars("X", date(2021, 3, 1), date(2021, 3, 3))
    assert [b.day for b in bars] == [date(2021, 3, 1), date(2021, 3, 3)]
    assert bars[1].volume == 30


def test_date_filter_inclusive() -> None:
    bars = source("yahoo_aapl_split").daily_bars("AAPL", date(2020, 8, 28), date(2020, 8, 28))
    assert [b.day for b in bars] == [date(2020, 8, 28)]


def test_exchange_timezone_date_not_utc() -> None:
    # Tokyo bars are stamped 15:00 UTC on the previous day.
    bars = source("yahoo_tokyo").daily_bars("7203.T", date(2021, 3, 1), date(2021, 3, 2))
    assert [b.day for b in bars] == [date(2021, 3, 1), date(2021, 3, 2)]


def test_request_url() -> None:
    urls: list[str] = []
    source("yahoo_tokyo", urls).daily_bars("^GSPC", date(2021, 3, 1), date(2021, 3, 2))
    parsed = urlparse(urls[0])
    assert parsed.path.endswith("/v8/finance/chart/%5EGSPC")
    q = parse_qs(parsed.query)
    assert q["interval"] == ["1d"] and q["events"] == ["div,splits"]
    assert int(q["period1"][0]) < int(q["period2"][0])


def test_error_result_raises() -> None:
    with pytest.raises(PriceSourceError):
        source("yahoo_error").daily_bars("ZZZ", date(2021, 1, 1), date(2021, 1, 31))


@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"chart": {"result": []}}'])
def test_bad_payloads_raise(body: bytes) -> None:
    with pytest.raises(PriceSourceError):
        YahooPriceSource(lambda _u: body, now=lambda: NOW).daily_bars(
            "X", date(2021, 1, 1), date(2021, 1, 31)
        )


def test_fetch_error_propagates() -> None:
    def fetch(_u: str) -> bytes:
        raise PriceSourceError("boom")

    with pytest.raises(PriceSourceError):
        YahooPriceSource(fetch, now=lambda: NOW).daily_bars(
            "X", date(2021, 1, 1), date(2021, 1, 31)
        )


def ts(y: int, m: int, d: int, h: int = 14) -> int:
    return int(datetime(y, m, d, h, tzinfo=UTC).timestamp())


def chart(
    rows: list[tuple[int, Any, Any, Any, Any, Any, Any]],
    splits: list[tuple[int, int, int]] | None = None,
    session_end: int | None = None,
) -> bytes:
    """Build a Yahoo-shaped payload; rows are (ts, o, h, l, c, adj, vol), UTC exchange."""
    meta: dict[str, Any] = {"exchangeTimezoneName": "UTC", "gmtoffset": 0}
    if session_end is not None:
        meta["currentTradingPeriod"] = {"regular": {"end": session_end}}
    result: dict[str, Any] = {
        "meta": meta,
        "timestamp": [r[0] for r in rows],
        "indicators": {
            "quote": [
                {
                    "open": [r[1] for r in rows],
                    "high": [r[2] for r in rows],
                    "low": [r[3] for r in rows],
                    "close": [r[4] for r in rows],
                    "volume": [r[6] for r in rows],
                }
            ],
            "adjclose": [{"adjclose": [r[5] for r in rows]}],
        },
    }
    if splits:
        result["events"] = {
            "splits": {str(t): {"date": t, "numerator": n, "denominator": d} for t, n, d in splits}
        }
    return json.dumps({"chart": {"result": [result], "error": None}}).encode()


def src(body: bytes, now: datetime = NOW) -> YahooPriceSource:
    return YahooPriceSource(lambda _u: body, now=lambda: now)


def test_split_after_end_is_still_undone() -> None:
    # Window ends before the 2020-08-31 split; Yahoo still split-adjusts these bars.
    urls: list[str] = []
    bars = source("yahoo_aapl_split", urls).daily_bars("AAPL", date(2020, 8, 3), date(2020, 8, 28))
    assert [b.day for b in bars] == [date(2020, 8, 27), date(2020, 8, 28)]
    assert bars[1].close == Decimal("499.23")
    period2 = int(parse_qs(urlparse(urls[0]).query)["period2"][0])
    assert period2 >= ts(2020, 8, 31)
    assert period2 == int(NOW.timestamp())


def test_reverse_split_and_multiple_splits() -> None:
    row = (ts(2021, 1, 4), 10, 12, 9, 11, 11, 1000)
    # 1:10 reverse split (ratio 0.1) then 2:1 split: ratio 0.2
    bars = src(chart([row], splits=[(ts(2021, 2, 1), 1, 10), (ts(2021, 3, 1), 2, 1)])).daily_bars(
        "X", date(2021, 1, 4), date(2021, 1, 4)
    )
    assert bars[0].close == Decimal("2.2")
    assert bars[0].open == Decimal("2")
    assert bars[0].volume == 5000


def test_bar_on_split_day_is_not_adjusted() -> None:
    rows = [(ts(2021, 2, 1), 10, 12, 9, 11, 11, 1000)]
    bars = src(chart(rows, splits=[(ts(2021, 2, 1), 2, 1)])).daily_bars(
        "X", date(2021, 2, 1), date(2021, 2, 1)
    )
    assert bars[0].close == Decimal("11") and bars[0].volume == 1000


def test_unfinished_bar_for_current_day_dropped() -> None:
    rows = [(ts(2021, 3, 1), 10, 12, 9, 11, 11, 1), (ts(2021, 3, 2), 10, 12, 9, 11, 11, 1)]
    body = chart(rows, session_end=ts(2021, 3, 2, 16))
    days = [
        b.day
        for b in src(body, datetime(2021, 3, 2, 12, tzinfo=UTC)).daily_bars(
            "X", date(2021, 3, 1), date(2021, 3, 2)
        )
    ]
    assert days == [date(2021, 3, 1)]
    after = src(body, datetime(2021, 3, 2, 17, tzinfo=UTC)).daily_bars(
        "X", date(2021, 3, 1), date(2021, 3, 2)
    )
    assert [b.day for b in after] == [date(2021, 3, 1), date(2021, 3, 2)]


def test_bad_values_skipped_not_crash() -> None:
    good = (ts(2021, 3, 1), 10, 12, 9, 11, 11, 1)
    rows = [
        good,
        (ts(2021, 3, 2), "abc", 12, 9, 11, 11, 1),
        (ts(2021, 3, 3), 10, 12, 9, float("nan"), 11, 1),
        (ts(2021, 3, 4), 10, 8, 9, 11, 11, 1),  # high < low
    ]
    body = chart(rows).replace(b"NaN", b'"NaN"')
    bars = src(body).daily_bars("X", date(2021, 3, 1), date(2021, 3, 4))
    assert [b.day for b in bars] == [date(2021, 3, 1)]


def test_bad_timestamp_raises() -> None:
    body = chart([(ts(2021, 3, 1), 10, 12, 9, 11, 11, 1)]).replace(
        str(ts(2021, 3, 1)).encode(), b'"x"'
    )
    with pytest.raises(PriceSourceError):
        src(body).daily_bars("X", date(2021, 3, 1), date(2021, 3, 1))


def test_column_length_mismatch_raises() -> None:
    data = json.loads(chart([(ts(2021, 3, 1), 10, 12, 9, 11, 11, 1)]))
    data["chart"]["result"][0]["indicators"]["quote"][0]["close"] = []
    with pytest.raises(PriceSourceError):
        src(json.dumps(data).encode()).daily_bars("X", date(2021, 3, 1), date(2021, 3, 1))


def test_duplicate_day_last_wins(caplog: pytest.LogCaptureFixture) -> None:
    rows = [(ts(2021, 3, 1, 10), 10, 12, 9, 11, 11, 1), (ts(2021, 3, 1, 12), 10, 12, 9, 10, 10, 2)]
    bars = src(chart(rows)).daily_bars("X", date(2021, 3, 1), date(2021, 3, 1))
    assert len(bars) == 1 and bars[0].volume == 2
    assert "duplicate" in caplog.text


class _Resp:
    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def read(self) -> bytes:
        return b"ok"


def test_urllib_fetch_sets_user_agent_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_urlopen(req: Any, timeout: float) -> _Resp:
        seen["ua"] = req.get_header("User-agent")
        seen["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(yahoo.urllib.request, "urlopen", fake_urlopen)
    assert yahoo.urllib_fetch("https://example.invalid/x") == b"ok"
    assert seen["ua"] == yahoo.USER_AGENT and seen["timeout"] == yahoo.TIMEOUT_SECONDS


def test_urllib_fetch_wraps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def http_error(req: Any, timeout: float) -> _Resp:
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many", None, None)  # type: ignore[arg-type]

    monkeypatch.setattr(yahoo.urllib.request, "urlopen", http_error)
    with pytest.raises(PriceSourceError, match="429"):
        yahoo.urllib_fetch("https://example.invalid/x")

    def timeout(req: Any, timeout: float) -> _Resp:
        raise TimeoutError("slow")

    monkeypatch.setattr(yahoo.urllib.request, "urlopen", timeout)
    with pytest.raises(PriceSourceError):
        yahoo.urllib_fetch("https://example.invalid/x")
