"""Dividend and split events, and their derivation from raw close vs adj_close.

Yahoo convention: for days before an ex-date the adjustment factor
f = adj_close / close is multiplied by (1 - div / close_prev) (dividend) or by
1/s (split with ratio s = new/old shares). So on day D, r = f_{D-1} / f_D equals
(1 - div / close_{D-1}) for a dividend and 1/s for a split.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from itertools import pairwise

from tradingbot.domain.market import Bar

DEFAULT_TOLERANCE = Decimal("0.00001")  # matches ADJ_CLOSE_REL_TOLERANCE in data sync
SPLIT_MATCH_TOLERANCE = Decimal("0.001")
_ONE = Decimal(1)
_SPLIT_RATIOS = tuple(
    Decimal(n) for n in (2, 3, 4, 5, 6, 7, 8, 10, 20, 25, 50, 100)
)  # forward; reverse splits use 1/n


@dataclass(frozen=True)
class Dividend:
    """Cash dividend per share (instrument currency), effective on `ex_date`."""

    symbol: str
    ex_date: date
    amount: Decimal


@dataclass(frozen=True)
class Split:
    """Split with ratio = new shares / old shares, effective on `day`."""

    symbol: str
    day: date
    ratio: Decimal

    def __post_init__(self) -> None:
        if not self.ratio.is_finite() or self.ratio <= 0:
            raise ValueError("split ratio must be a finite Decimal > 0")


@dataclass(frozen=True)
class CorporateActions:
    dividends: tuple[Dividend, ...] = ()
    splits: tuple[Split, ...] = ()


def derive_corporate_actions(
    bars: Sequence[Bar], *, symbol: str, tolerance: Decimal = DEFAULT_TOLERANCE
) -> CorporateActions:
    """Derive dividends and splits from the adjustment factor.

    Factor moves that are neither a dividend (r < 1) nor a recognised split ratio
    raise ValueError instead of being ignored.
    """
    dividends: list[Dividend] = []
    splits: list[Split] = []
    # Pin the precision so the derived amounts do not depend on the caller's ambient context.
    with localcontext(Context(prec=28)):
        for prev, cur in pairwise(bars):
            if cur.day <= prev.day:
                raise ValueError("bars must be ascending with unique days")
            r = (prev.adj_close / prev.close) / (cur.adj_close / cur.close)
            if abs(r - _ONE) <= tolerance:
                continue
            ratio = _split_ratio(r)
            if ratio is not None:
                splits.append(Split(symbol, cur.day, ratio))
            elif r < _ONE:
                amount = (prev.close * (_ONE - r)).quantize(Decimal("0.0001"), ROUND_HALF_UP)
                dividends.append(Dividend(symbol, cur.day, amount))
            else:
                raise ValueError(
                    f"{symbol} {cur.day}: adjustment factor moved the wrong way (r={r})"
                )
    return CorporateActions(tuple(dividends), tuple(splits))


def _split_ratio(r: Decimal) -> Decimal | None:
    """Split ratio s with 1/s ~= r, if r is near a typical split ratio."""
    s = _ONE / r
    for n in _SPLIT_RATIOS:
        for cand in (n, _ONE / n):
            if abs(s / cand - _ONE) <= SPLIT_MATCH_TOLERANCE:
                return cand
    return None
