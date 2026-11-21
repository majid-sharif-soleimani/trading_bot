"""Yahoo Finance daily-bar adapter (chart JSON endpoint, stdlib only).

Yahoo's quote open/high/low/close and volume are split-adjusted but not
dividend-adjusted; `adjclose` is adjusted for both. Bars here want raw
(as traded) prices, so the split adjustment is undone using `events.splits`:
for a bar dated before a split, prices are multiplied and volume divided by
numerator/denominator. `adj_close` passes through unchanged.

Prices are quantized to 6 decimal places. Dates are exchange-local trading
dates (from `meta.exchangeTimezoneName`, falling back to `meta.gmtoffset`).
"""

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tradingbot.data.sources import PriceSourceError
from tradingbot.domain.market import Bar

log = logging.getLogger(__name__)

BASE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
USER_AGENT = "Mozilla/5.0 (compatible; tradingbot/0.1)"
TIMEOUT_SECONDS = 15
_PRICE_QUANTUM = Decimal("0.000001")

Fetch = Callable[[str], bytes]
Clock = Callable[[], datetime]


def urllib_fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as resp:
            data: bytes = resp.read()
            return data
    except urllib.error.HTTPError as exc:
        raise PriceSourceError(f"HTTP {exc.code} fetching {url}") from exc
    except OSError as exc:  # URLError and timeouts are OSError subclasses
        raise PriceSourceError(f"network error fetching {url}: {exc}") from exc


def _tz(meta: dict[str, Any]) -> tzinfo:
    name = meta.get("exchangeTimezoneName")
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            log.warning("unknown timezone %r, falling back to gmtoffset (no DST)", name)
    else:
        log.warning("no exchangeTimezoneName, falling back to gmtoffset (no DST)")
    return timezone(timedelta(seconds=int(meta.get("gmtoffset", 0))))


def _local_day(ts: int, tz: tzinfo) -> date:
    return datetime.fromtimestamp(ts, tz=UTC).astimezone(tz).date()


def _dec(x: Any) -> Decimal:
    if isinstance(x, bool) or not isinstance(x, int | float | str):
        raise ValueError(f"not a number: {x!r}")
    d = Decimal(str(x))
    if not d.is_finite():
        raise ValueError(f"not finite: {x!r}")
    return d


def _q(x: Decimal) -> Decimal:
    return x.quantize(_PRICE_QUANTUM)


def _split_ratio(day: date, splits: list[tuple[date, Decimal]]) -> Decimal:
    """Product of split ratios for splits dated after `day`."""
    ratio = Decimal(1)
    for split_day, r in splits:
        if split_day > day:
            ratio *= r
    return ratio


class YahooPriceSource:
    def __init__(self, fetch: Fetch = urllib_fetch, now: Clock = lambda: datetime.now(UTC)) -> None:
        self._fetch = fetch
        self._now = now

    def daily_bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        if start > end:
            raise ValueError("start must not be after end")
        now = self._now()
        p1 = int(datetime.combine(start - timedelta(days=1), time.min, UTC).timestamp())
        p2_floor = datetime.combine(end + timedelta(days=2), time.min, UTC)
        p2 = int(max(now, p2_floor).timestamp())
        url = (
            f"{BASE_URL}{quote(symbol, safe='')}"
            f"?period1={p1}&period2={p2}&interval=1d&events=div,splits"
        )
        try:
            raw = self._fetch(url)
            try:
                payload = json.loads(raw)
            except ValueError as exc:
                raise PriceSourceError(f"invalid JSON for {symbol}") from exc
            return _parse(symbol, payload, start, end, now)
        except PriceSourceError as exc:
            log.warning("price fetch failed for %s: %s", symbol, exc)
            raise


def _parse(symbol: str, payload: Any, start: date, end: date, now: datetime) -> list[Bar]:
    try:
        chart = payload["chart"]
        if chart.get("error"):
            raise PriceSourceError(f"Yahoo error for {symbol}: {chart['error']}")
        results = chart.get("result")
        if not results:
            raise PriceSourceError(f"no result for {symbol}")
        result = results[0]
        meta = result.get("meta", {})
        tz = _tz(meta)
        timestamps = result.get("timestamp") or []
        days = [_local_day(int(t), tz) for t in timestamps]
        quotes = result["indicators"]["quote"][0]
        adj = result["indicators"]["adjclose"][0]["adjclose"]
        splits = [
            (_local_day(int(s["date"]), tz), _dec(s["numerator"]) / _dec(s["denominator"]))
            for s in (result.get("events", {}).get("splits") or {}).values()
        ]
        opens, highs, lows, closes, vols = (
            quotes[k] for k in ("open", "high", "low", "close", "volume")
        )
        if not all(len(c) == len(timestamps) for c in (opens, highs, lows, closes, vols, adj)):
            raise PriceSourceError(f"column length mismatch for {symbol}")
        session_end = (meta.get("currentTradingPeriod") or {}).get("regular", {}).get("end")
        session_end_ts = None if session_end is None else int(session_end)
    except PriceSourceError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError, OSError) as exc:
        raise PriceSourceError(f"unexpected response shape for {symbol}: {exc!r}") from exc

    today = now.astimezone(tz).date()
    session_closed = session_end_ts is not None and now.timestamp() >= session_end_ts
    bars: dict[date, Bar] = {}
    skipped = 0
    for i, day in enumerate(days):
        if not start <= day <= end:
            continue
        if day == today and not session_closed:
            log.info("%s %s: session not closed, unfinished bar dropped", symbol, day)
            skipped += 1
            continue
        try:
            bar = _to_bar(
                day,
                (opens[i], highs[i], lows[i], closes[i], adj[i], vols[i]),
                _split_ratio(day, splits),
            )
        except (ValueError, TypeError, ArithmeticError) as exc:  # incl. InvalidOperation
            log.warning("%s %s: bad row skipped (%s)", symbol, day, exc)
            skipped += 1
            continue
        if day in bars:
            log.warning("%s %s: duplicate day, last row wins", symbol, day)
        bars[day] = bar
    if skipped:
        log.warning("%s: %d row(s) skipped", symbol, skipped)
    return [bars[d] for d in sorted(bars)]


def _to_bar(day: date, row: tuple[Any, ...], ratio: Decimal) -> Bar:
    o, h, lo, c, a, v = row
    if any(x is None for x in row):
        raise ValueError("null value")
    return Bar(
        day=day,
        open=_q(_dec(o) * ratio),
        high=_q(_dec(h) * ratio),
        low=_q(_dec(lo) * ratio),
        close=_q(_dec(c) * ratio),
        adj_close=_q(_dec(a)),
        volume=int((_dec(v) / ratio).to_integral_value()),
    )
