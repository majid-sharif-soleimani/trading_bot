from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from tradingbot.data.calendars import trading_days
from tradingbot.data.quality import (
    Coverage,
    Finding,
    QualityReport,
    check_extra_bars,
    check_fx_gaps,
    check_gaps,
    check_jumps,
    check_stale,
    console_summary,
    render_markdown,
    write_report,
)
from tradingbot.domain.market import Bar


def bar(day: date, close: str = "100", adj: str | None = None) -> Bar:
    c = Decimal(close)
    return Bar(day, c, c, c, c, Decimal(adj if adj is not None else close), 1000)


def test_missing_trading_day() -> None:
    sessions = trading_days("XSTO", date(2024, 6, 3), date(2024, 6, 7))
    bars = [bar(d) for d in sessions if d != date(2024, 6, 5)]
    found = check_gaps("X", bars, sessions)
    assert [f.day for f in found] == [date(2024, 6, 5)]


def test_no_gap_outside_first_last() -> None:
    sessions = trading_days("XSTO", date(2024, 6, 3), date(2024, 6, 7))
    assert check_gaps("X", [bar(date(2024, 6, 4)), bar(date(2024, 6, 5))], sessions) == []
    assert check_gaps("X", [], sessions) == []


def test_bar_on_holiday() -> None:
    midsummer_eve = date(2024, 6, 21)
    sessions = trading_days("XSTO", date(2024, 6, 19), date(2024, 6, 24))
    found = check_extra_bars("X", [bar(date(2024, 6, 20)), bar(midsummer_eve)], sessions)
    assert [(f.day, f.kind) for f in found] == [(midsummer_eve, "calendar_disagreement")]


def test_zero_volume_bar_on_holiday_is_filler() -> None:
    midsummer_eve = date(2024, 6, 21)
    sessions = trading_days("XSTO", date(2024, 6, 19), date(2024, 6, 24))
    c = Decimal("100")
    filler = Bar(midsummer_eve, c, c, c, c, c, 0)
    assert [f.kind for f in check_extra_bars("X", [filler], sessions)] == ["extra_bar"]


def test_adj_jump_flagged() -> None:
    bars = [bar(date(2024, 6, 3), "100"), bar(date(2024, 6, 4), "140")]
    found = check_jumps("X", bars)
    assert [f.kind for f in found] == ["adj_jump"]  # raw and adj moved together: not unmatched


def test_small_move_not_flagged() -> None:
    assert check_jumps("X", [bar(date(2024, 6, 3), "100"), bar(date(2024, 6, 4), "120")]) == []


def test_raw_jump_without_adj_move_flagged() -> None:
    bars = [bar(date(2024, 6, 3), "100", "100"), bar(date(2024, 6, 4), "50", "100")]
    found = check_jumps("X", bars)
    assert [f.kind for f in found] == ["raw_jump_unmatched"]


def test_threshold_configurable() -> None:
    bars = [bar(date(2024, 6, 3), "100"), bar(date(2024, 6, 4), "120")]
    assert [f.kind for f in check_jumps("X", bars, Decimal("0.1"))] == ["adj_jump"]


def test_staleness() -> None:
    expected = date(2024, 6, 7)
    assert check_stale("X", date(2024, 6, 7), expected) == []
    assert [f.kind for f in check_stale("X", date(2024, 6, 5), expected)] == ["stale"]


def test_fx_gap() -> None:
    d = date(2024, 6, 1)
    days = [d, d + timedelta(days=4), d + timedelta(days=12), d + timedelta(days=19)]
    found = check_fx_gaps("EUR/SEK", days)
    assert [f.day for f in found] == [d + timedelta(days=12)]  # 8 days; 7 is allowed


def test_report_contains_coverage_and_findings(tmp_path: Path) -> None:
    report = QualityReport(
        generated=date(2024, 6, 10),
        coverage=[Coverage("ABC", date(2024, 1, 2), date(2024, 6, 7), 100)],
        findings=[Finding("ABC", "gap", date(2024, 3, 1), "no bar on trading day")],
    )
    path = tmp_path / "out" / "dq.md"
    write_report(report, path)
    text = path.read_text(encoding="utf-8")
    assert "2024-06-10" in text
    assert "| ABC | 2024-01-02 | 2024-06-07 | 100 |" in text
    assert "ABC: gap 2024-03-01" in text
    assert "None." in render_markdown(QualityReport(generated=date(2024, 6, 10)))
    assert "1 findings (gap=1)" in console_summary(report)
