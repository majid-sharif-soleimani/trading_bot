from datetime import date, timedelta
from decimal import Context, localcontext
from decimal import Decimal as D
from pathlib import Path

import pytest

from tradingbot.backtest.corporate_actions import derive_corporate_actions
from tradingbot.backtest.supplemental import (
    SupplementalDividend,
    SupplementalError,
    apply_supplemental,
    load_supplemental_dividends,
)
from tradingbot.data.universe import load_universe
from tradingbot.domain.market import Bar

START = date(2024, 6, 3)


def _series(n: int = 30, skip: int | None = None) -> list[Bar]:
    out = []
    for i in range(n):
        if i == skip:
            continue
        p = D(100) + i
        out.append(Bar(START + timedelta(days=i), p, p, p, p, p, 1))
    return out


def prev_day(d: date) -> date:
    return d - timedelta(days=1)


def apply(bars: list[Bar], symbol: str, items: list[SupplementalDividend]) -> list[Bar]:
    return apply_supplemental(bars, symbol, items, previous_session=prev_day)


EX = START + timedelta(days=15)
ITEM = SupplementalDividend("X", EX, D("13.9"), "https://example.invalid/x")


def test_derived_amount_is_exact_to_four_places() -> None:
    fixed = apply(_series(), "X", [ITEM])
    (div,) = derive_corporate_actions(fixed, symbol="X").dividends
    assert (div.ex_date, div.amount) == (EX, D("13.9000"))


def test_later_dividends_unchanged_and_stored_bars_untouched() -> None:
    raw = _series()
    # A vendor dividend of 2.00 later in the series (Yahoo convention) at index 25.
    later = START + timedelta(days=25)
    f = 1 - D(2) / raw[24].close
    raw = [
        Bar(b.day, b.open, b.high, b.low, b.close, b.adj_close * (f if b.day < later else 1), 1)
        for b in raw
    ]
    before = list(raw)
    fixed = apply(raw, "X", [ITEM])
    assert raw == before
    divs = derive_corporate_actions(fixed, symbol="X").dividends
    assert [(d.ex_date, d.amount) for d in divs] == [(EX, D("13.9000")), (later, D("2.0000"))]


def test_other_symbols_identical() -> None:
    raw = _series()
    assert apply(raw, "Y", [ITEM]) == raw


def _with_vendor_dividend(raw: list[Bar], offset: int) -> list[Bar]:
    """Vendor dividend of 2.00 whose factor move falls `offset` sessions from the ex-date."""
    k = 15 + offset
    f = 1 - D(2) / raw[k - 1].close
    return [
        Bar(b.day, b.open, b.high, b.low, b.close, b.adj_close * (f if i < k else 1), 1)
        for i, b in enumerate(raw)
    ]


@pytest.mark.parametrize("offset", [-5, -1, 0, 1, 5])
def test_double_count_guard_within_five_sessions(offset: int) -> None:
    with pytest.raises(SupplementalError, match="factor move already present"):
        apply(_with_vendor_dividend(_series(), offset), "X", [ITEM])


@pytest.mark.parametrize("offset", [-6, 6])
def test_vendor_dividend_just_outside_the_window_is_accepted(offset: int) -> None:
    fixed = apply(_with_vendor_dividend(_series(), offset), "X", [ITEM])
    divs = derive_corporate_actions(fixed, symbol="X").dividends
    assert (
        sorted((d.ex_date, d.amount) for d in divs)
        == [
            (EX, D("13.9000")),
            (EX + timedelta(days=offset), D("2.0000")),
        ][:: 1 if offset > 0 else -1]
    )


def test_two_supplemental_items_within_five_sessions_name_the_cause() -> None:
    other = SupplementalDividend("X", EX + timedelta(days=4), D("1"), "s")
    with pytest.raises(SupplementalError, match="another supplemental dividend"):
        apply(_series(), "X", [other, ITEM])


def test_unsorted_items_for_one_symbol_are_all_applied() -> None:
    a = SupplementalDividend("X", START + timedelta(days=22), D("3"), "s")
    b = SupplementalDividend("X", START + timedelta(days=8), D("2"), "s")
    fixed = apply(_series(), "X", [a, ITEM, b])
    divs = derive_corporate_actions(fixed, symbol="X").dividends
    assert [(d.ex_date.day - START.day, d.amount) for d in divs] == [
        (8, D("2.0000")),
        (15, D("13.9000")),
        (22, D("3.0000")),
    ]


def test_golden_adjustment_literal() -> None:
    # Previous close 114, D 13.9: adj before the ex-date is multiplied by 100.1 / 114.
    raw = _series()
    assert raw[14].close == D(114)
    fixed = apply(raw, "X", [ITEM])
    assert abs(fixed[14].adj_close - D("100.1")) < D("1e-24")  # 114 * 100.1 / 114
    assert abs(fixed[13].adj_close - D(113) * D("100.1") / D(114)) < D("1e-24")
    assert fixed[15:] == raw[15:]


def test_amount_not_below_previous_close_raises() -> None:
    big = SupplementalDividend("X", EX, D("114"), "s")
    with pytest.raises(SupplementalError, match="exceeds"):
        apply(_series(), "X", [big])


def test_item_before_first_stored_bar_raises() -> None:
    early = SupplementalDividend("X", START - timedelta(days=30), D("1"), "s")
    with pytest.raises(SupplementalError, match="no bar"):
        apply(_series(), "X", [early])


def test_previous_bar_must_be_the_previous_trading_day() -> None:
    with pytest.raises(SupplementalError, match="previous trading day"):
        apply(_series(skip=14), "X", [ITEM])


def test_missing_ex_date_bar_raises() -> None:
    with pytest.raises(SupplementalError, match="no bar"):
        apply(_series(skip=15), "X", [ITEM])


def test_ex_date_on_first_bar_raises() -> None:
    item = SupplementalDividend("X", START, D("1"), "s")
    with pytest.raises(SupplementalError, match="previous trading day"):
        apply(_series(), "X", [item])


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "s.yaml"
    p.write_text(body, encoding="utf-8")
    return p


GOOD = """dividends:
  - {symbol: X, ex_date: 2010-06-08, amount: 18.01, source: "https://e.invalid/a"}
  - {symbol: X, ex_date: 2011-06-09, amount: 13.90, source: "https://e.invalid/b"}
"""


def test_loader_parses_exact_decimals(tmp_path: Path) -> None:
    items = load_supplemental_dividends(_write(tmp_path, GOOD), {"X"})
    assert [(i.ex_date, i.amount) for i in items] == [
        (date(2010, 6, 8), D("18.01")),
        (date(2011, 6, 9), D("13.90")),
    ]


@pytest.mark.parametrize(
    "body",
    [
        GOOD + "  - {symbol: X, ex_date: 2010-06-08, amount: 1.5, source: s}\n",  # duplicate
        GOOD + "  - {symbol: Z, ex_date: 2010-06-08, amount: 1.5, source: s}\n",  # unknown symbol
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: 0, source: s}\n",
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: 18, source: s}\n",  # int
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: '18.01', source: s}\n",
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: true, source: s}\n",
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: .inf, source: s}\n",
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: 1.5}\n",  # no source
        "dividends:\n  - {symbol: X, ex_date: 2010-06-08, amount: 1.5, source: s, x: 1}\n",
        "dividends:\n  - {symbol: X, ex_date: '2010-06-08', amount: 1.5, source: s}\n",
        "dividends: [\n",
        "other: []\n",
    ],
)
def test_loader_rejects_bad_files(tmp_path: Path, body: str) -> None:
    with pytest.raises(SupplementalError):
        load_supplemental_dividends(_write(tmp_path, body), {"X"})


def test_loader_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SupplementalError):
        load_supplemental_dividends(tmp_path / "nope.yaml", {"X"})


def test_shipped_config_loads() -> None:
    config = Path(__file__).parents[2] / "config"
    symbols = [e.instrument.symbol for e in load_universe(config / "universe.yaml")]
    items = load_supplemental_dividends(config / "supplemental_dividends.yaml", symbols)
    assert [(i.ex_date.isoformat(), str(i.amount)) for i in items] == [
        ("2010-06-08", "18.01"),
        ("2011-06-09", "13.90"),
        ("2012-06-11", "14.43"),
    ]


def test_symbols_are_validated_before_duplicates(tmp_path: Path) -> None:
    body = (
        "dividends:\n"
        "  - {symbol: Z, ex_date: 2010-06-08, amount: 1.5, source: s}\n"
        "  - {symbol: Z, ex_date: 2010-06-08, amount: 1.5, source: s}\n"
    )
    with pytest.raises(SupplementalError, match="unknown symbol Z"):
        load_supplemental_dividends(_write(tmp_path, body), {"X"})


def test_application_ignores_a_low_precision_ambient_context() -> None:
    expected = apply(_series(), "X", [ITEM])
    with localcontext(Context(prec=6)):
        assert apply(_series(), "X", [ITEM]) == expected
