from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.data.quality import Coverage, Finding, QualityReport
from tradingbot.data.sync import InstrumentResult, SyncSummary

runner = CliRunner()


def test_help() -> None:
    result = runner.invoke(cli.app, ["data", "--help"])
    assert result.exit_code == 0
    assert "sync" in result.output
    assert "quality" in result.output


def patch_quality(monkeypatch: pytest.MonkeyPatch, findings: list[Finding]) -> None:
    monkeypatch.setattr(cli, "_session_factory", lambda: _FakeSession)
    monkeypatch.setattr(
        cli,
        "build_report",
        lambda session, today, threshold: QualityReport(
            date(2024, 6, 10), [Coverage("ABC", None, None, 0)], findings
        ),
    )


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_quality_writes_report(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    patch_quality(monkeypatch, [Finding("ABC", "gap", None, "x")])
    out = tmp_path / "r.md"
    result = runner.invoke(cli.app, ["data", "quality", "--report", str(out)])
    assert result.exit_code == 0
    assert "ABC" in out.read_text(encoding="utf-8")


def test_quality_strict_exits_nonzero_on_findings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_quality(monkeypatch, [Finding("ABC", "gap", None, "x")])
    args = ["data", "quality", "--strict", "--report", str(tmp_path / "r.md")]
    assert runner.invoke(cli.app, args).exit_code == 1
    patch_quality(monkeypatch, [])
    assert runner.invoke(cli.app, args).exit_code == 0


def test_sync_exits_nonzero_on_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    patch_quality(monkeypatch, [])
    monkeypatch.setattr(cli, "load_universe", lambda path: [])
    summary = SyncSummary([InstrumentResult("OK", 1, 0)], [], ["BAD: boom"])
    monkeypatch.setattr(cli, "sync_all", lambda *a, **k: summary)
    result = runner.invoke(cli.app, ["data", "sync", "--report", str(tmp_path / "r.md")])
    assert result.exit_code == 1
    assert "FAILED BAD" in result.output


def test_sync_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    patch_quality(monkeypatch, [])
    monkeypatch.setattr(cli, "load_universe", lambda path: [])
    monkeypatch.setattr(cli, "sync_all", lambda *a, **k: SyncSummary())
    result = runner.invoke(cli.app, ["data", "sync", "--report", str(tmp_path / "r.md")])
    assert result.exit_code == 0


def test_sync_bad_universe(tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["data", "sync", "--universe", str(tmp_path / "none.yaml")])
    assert result.exit_code == 2
