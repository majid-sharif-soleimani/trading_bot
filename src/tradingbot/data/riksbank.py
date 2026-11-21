"""Sveriges Riksbank SWEA adapter for daily SEK fixing rates (stdlib only).

Endpoint: `{BASE_URL}{seriesId}/{from}/{to}` returns `[{"date": ..., "value": ...}]`,
banking days only. An empty body, 204 or `[]` means no observations in the range.

Malformed rows are rejected (the whole call raises `FxSourceError`) instead of
skipped: a silently dropped day would make the lookup fall back to an older rate.
"""

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from tradingbot.data.sources import FxSourceError
from tradingbot.domain.market import FxRate

log = logging.getLogger(__name__)

BASE_URL = "https://api.riksbank.se/swea/v1/Observations/"
USER_AGENT = "tradingbot/0.1"
TIMEOUT_SECONDS = 15
SOURCE_NAME = "riksbank"

Fetch = Callable[[str], bytes]


@dataclass(frozen=True)
class _Series:
    series_id: str
    units: int  # foreign units the quoted value refers to


# Some Riksbank series are quoted per 100 units, so the unit is carried explicitly.
# Both series below are SEK per 1 unit.
_SERIES: dict[tuple[str, str], _Series] = {
    ("EUR", "SEK"): _Series("SEKEURPMI", 1),
    ("USD", "SEK"): _Series("SEKUSDPMI", 1),
}


def urllib_fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as resp:
            data: bytes = resp.read()
            return data
    except urllib.error.HTTPError as exc:
        raise FxSourceError(f"HTTP {exc.code} fetching {url}") from exc
    except OSError as exc:  # URLError and timeouts are OSError subclasses
        raise FxSourceError(f"network error fetching {url}: {exc}") from exc


class RiksbankFxSource:
    def __init__(self, fetch: Fetch = urllib_fetch) -> None:
        self._fetch = fetch

    def daily_rates(self, base: str, quote: str, start: date, end: date) -> list[FxRate]:
        series = _SERIES.get((base, quote))
        if series is None:
            raise FxSourceError(f"unsupported pair {base}/{quote}")
        if start > end:
            raise ValueError("start must not be after end")
        url = f"{BASE_URL}{series.series_id}/{start.isoformat()}/{end.isoformat()}"
        try:
            raw = self._fetch(url)
            if not raw.strip():
                return []
            try:
                payload = json.loads(raw, parse_float=Decimal)
            except ValueError as exc:
                raise FxSourceError(f"invalid JSON for {base}/{quote}") from exc
            return _parse(base, quote, series, payload, start, end)
        except FxSourceError as exc:
            log.warning("fx fetch failed for %s/%s: %s", base, quote, exc)
            raise


def _parse(
    base: str, quote: str, series: _Series, payload: Any, start: date, end: date
) -> list[FxRate]:
    if not isinstance(payload, list):
        raise FxSourceError(f"unexpected response shape for {base}/{quote}")
    rates: list[FxRate] = []
    prev: date | None = None
    for row in payload:
        try:
            day = date.fromisoformat(row["date"])
            value = row["value"]
            if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
                raise ValueError(f"not a number: {value!r}")
            rate = Decimal(value) / series.units
            if not rate.is_finite() or rate <= 0:
                raise ValueError(f"bad rate: {value!r}")
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise FxSourceError(f"malformed row {row!r} for {base}/{quote}: {exc}") from exc
        if not start <= day <= end:
            raise FxSourceError(f"{day} outside requested range for {base}/{quote}")
        if prev is not None and day <= prev:
            raise FxSourceError(f"dates not strictly ascending at {day} for {base}/{quote}")
        prev = day
        rates.append(FxRate(base=base, quote=quote, day=day, rate=rate))
    return rates
