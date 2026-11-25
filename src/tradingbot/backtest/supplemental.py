"""Supplemental dividends: cash dividends the vendor series lacks, applied as an adj_close fix.

For a dividend D on ex-date E, every adj_close before E is multiplied by (1 - D / close_prev),
the Yahoo convention, so `derive_corporate_actions` later yields D as a cash dividend. Nothing
is injected separately and stored rows are never modified.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Context, Decimal, localcontext
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError, field_validator

from tradingbot.domain.market import Bar
from tradingbot.yamlio import decimal_yaml_loader

GUARD_SESSIONS = 5
GUARD_TOLERANCE = Decimal("0.00001")  # same as the derivation tolerance


class SupplementalError(ValueError):
    """The supplemental dividend file or its application is invalid."""


@dataclass(frozen=True)
class SupplementalDividend:
    symbol: str
    ex_date: date
    amount: Decimal
    source: str


class _Item(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    symbol: StrictStr
    ex_date: date
    amount: Decimal
    source: StrictStr

    @field_validator("amount")
    @classmethod
    def _positive(cls, v: Decimal) -> Decimal:
        if not v.is_finite() or v <= 0:
            raise ValueError("amount must be a finite Decimal > 0")
        return v

    @field_validator("symbol", "source")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    dividends: list[_Item]


def load_supplemental_dividends(
    path: Path, known_symbols: Collection[str]
) -> tuple[SupplementalDividend, ...]:
    """Load and validate the file; symbols outside `known_symbols` are rejected."""
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.load(text, Loader=decimal_yaml_loader())
    except (OSError, UnicodeDecodeError) as exc:
        raise SupplementalError(f"{path.name}: cannot read file: {type(exc).__name__}") from None
    except yaml.YAMLError as exc:
        raise SupplementalError(f"{path.name}: invalid YAML: {exc}") from None
    try:
        parsed = _File.model_validate(data or {})
    except ValidationError as exc:
        raise SupplementalError(f"{path.name}: {exc}") from None
    items = tuple(
        SupplementalDividend(i.symbol, i.ex_date, i.amount, i.source) for i in parsed.dividends
    )
    for it in items:
        if it.symbol not in known_symbols:
            raise SupplementalError(f"unknown symbol {it.symbol} in {path.name}")
    seen: set[tuple[str, date]] = set()
    for it in items:
        if (it.symbol, it.ex_date) in seen:
            raise SupplementalError(f"duplicate supplemental dividend {it.symbol} {it.ex_date}")
        seen.add((it.symbol, it.ex_date))
    return items


def apply_supplemental(
    bars: Sequence[Bar],
    symbol: str,
    items: Sequence[SupplementalDividend],
    *,
    previous_session: Callable[[date], date],
) -> list[Bar]:
    """Return bars with adj_close corrected for the items of `symbol` (others are ignored).

    `previous_session` maps a day to the previous trading day of the instrument's exchange; the
    bar before the ex-date must be on that day, so a stored gap cannot distort the factor.
    """
    out = list(bars)
    applied: set[date] = set()
    with localcontext(Context(prec=28)):
        for it in sorted((i for i in items if i.symbol == symbol), key=lambda i: i.ex_date):
            idx = next((k for k, b in enumerate(out) if b.day == it.ex_date), None)
            if idx is None:
                raise SupplementalError(f"{symbol} {it.ex_date}: no bar on the ex-date")
            if idx == 0 or out[idx - 1].day != previous_session(it.ex_date):
                raise SupplementalError(
                    f"{symbol} {it.ex_date}: previous trading day has no stored bar"
                )
            lo, hi = max(1, idx - GUARD_SESSIONS), min(len(out) - 1, idx + GUARD_SESSIONS)
            for k in range(lo, hi + 1):
                prev, cur = out[k - 1], out[k]
                r = (prev.adj_close / prev.close) / (cur.adj_close / cur.close)
                if abs(r - 1) > GUARD_TOLERANCE:
                    cause = (
                        "another supplemental dividend within"
                        if cur.day in applied
                        else "a factor move already present within"
                    )
                    raise SupplementalError(
                        f"{symbol} {it.ex_date}: {cause} {GUARD_SESSIONS} sessions (on {cur.day})"
                    )
            factor = 1 - it.amount / out[idx - 1].close
            if factor <= 0:
                raise SupplementalError(f"{symbol} {it.ex_date}: amount exceeds the previous close")
            for k in range(idx):
                out[k] = replace(out[k], adj_close=out[k].adj_close * factor)
            applied.add(it.ex_date)
    return out
