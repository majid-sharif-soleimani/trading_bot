from pathlib import Path

import pytest
from run_helpers import BENCH, synthetic_inputs
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.data.universe import UniverseEntry

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None


@pytest.fixture(autouse=True)
def fake_data(monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = synthetic_inputs()
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    monkeypatch.setattr(cli, "_session_factory", lambda: _FakeSession)
    monkeypatch.setattr(cli, "load_universe", lambda path: entries)
    monkeypatch.setattr(cli, "_known_symbols", lambda entries: {"XACT-SVERIGE"})
    monkeypatch.setattr(cli, "load_inputs", lambda session, e, end, supplemental=(): inputs)


def invoke(tmp_path: Path, *args: str) -> tuple[int, str, Path]:
    out = tmp_path / "r.html"
    costs = ROOT / "config" / "costs.yaml"
    res = runner.invoke(cli.app, ["backtest", "--out", str(out), "--costs", str(costs), *args])
    return res.exit_code, res.output, out


def test_all_strategies_report(tmp_path: Path) -> None:
    code, output, out = invoke(tmp_path, "--start", "2011-01-03")
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    for name in ("buy_and_hold", "trend", "momentum", "benchmark (BCH)"):
        assert name in html
        assert f"{name}: CAGR" in output
    assert "Report written to" in output


def test_end_after_last_day_is_clamped(tmp_path: Path) -> None:
    code, output, out = invoke(tmp_path, "--end", "2030-01-01")
    assert code == 0, output
    assert "2011-01-03 to 2012-03-30" in out.read_text(encoding="utf-8")


def test_single_strategy_with_params(tmp_path: Path) -> None:
    code, output, _ = invoke(
        tmp_path, "--strategy", "trend", "--params", '{"window": 20}', "--schedule", "weekly"
    )
    assert code == 0, output


@pytest.mark.parametrize(
    "args",
    [
        ["--strategy", "nope"],
        ["--start", "2011-13-01"],
        ["--start", "2012-01-01", "--end", "2011-01-01"],
        ["--schedule", "yearly"],
        ["--params", '{"window": 20}'],  # three strategies
        ["--strategy", "trend", "--params", "[1]"],
        ["--strategy", "trend", "--params", "{"],
        ["--cash", "0"],
        ["--symbols", "ZZZ"],
        ["--start", "2030-01-01", "--end", "2030-02-01"],
        ["--symbols", "AAA,ZZZ"],
    ],
)
def test_bad_input_exits_nonzero(tmp_path: Path, args: list[str]) -> None:
    code, output, out = invoke(tmp_path, *args)
    assert code != 0
    assert "error:" in output
    assert not out.exists()
