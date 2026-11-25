"""The CLI hands the shipped supplemental dividends to load_inputs and rejects typos."""

import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from run_helpers import BENCH, synthetic_inputs
from typer.testing import CliRunner

from tradingbot import cli
from tradingbot.backtest.supplemental import SupplementalDividend
from tradingbot.data.universe import UniverseEntry
from tradingbot.domain.market import Instrument

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]
COSTS = ROOT / "config" / "costs.yaml"
EXPECTED = {
    ("XACT-SVERIGE", date(2010, 6, 8), D("18.01")),
    ("XACT-SVERIGE", date(2011, 6, 9), D("13.90")),
    ("XACT-SVERIGE", date(2012, 6, 11), D("14.43")),
}


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None


@pytest.fixture
def received(monkeypatch: pytest.MonkeyPatch) -> list[tuple[SupplementalDividend, ...]]:
    inputs = synthetic_inputs()
    entries = [UniverseEntry(i, i.symbol, None, i is BENCH) for i in inputs.instruments]
    # XACT-SVERIGE is known (default universe) but not loaded in this run's entries.
    default_universe = _xact_entry()
    got: list[tuple[SupplementalDividend, ...]] = []

    def fake_load_inputs(session: Any, e: Any, end: Any, supplemental: Any) -> Any:
        got.append(tuple(supplemental))
        return inputs

    monkeypatch.setattr(cli, "_session_factory", lambda: _FakeSession)
    monkeypatch.setattr(
        cli,
        "load_universe",
        lambda path: default_universe if Path(path) == cli.DEFAULT_UNIVERSE_PATH else entries,
    )
    monkeypatch.setattr(cli, "load_inputs", fake_load_inputs)
    return got


def _xact_entry() -> list[UniverseEntry]:
    inst = Instrument("XACT-SVERIGE", "SE0001056045", "XSTO", "SEK")
    return [UniverseEntry(inst, "XACT-SVERIGE.ST", None, False)]


def _argv(command: str, tmp_path: Path) -> list[str]:
    # The run's own universe path differs from the default one read by `_known_symbols`.
    argv = [
        *(command, "--universe", str(tmp_path / "run-universe.yaml")),
        *("--out", str(tmp_path / "r.html"), "--costs", str(COSTS)),
    ]
    if command == "multi-backtest":
        traders = tmp_path / "traders.yaml"
        traders.write_text(
            "traders:\n  - id: t-a\n    strategy: buy_and_hold\n"
            "    params: {weights: {AAA: 0.5, BBB: 0.5}}\n    universe: [AAA, BBB]\n"
            "    schedule: monthly\n    budget_share: 0.5\n    approval: auto\n"
            "    account: acct\n    enabled: true\n",
            encoding="utf-8",
        )
        argv += ["--traders", str(traders), "--risk", str(ROOT / "config" / "risk.yaml")]
    return argv


COMMANDS = ["backtest", "robustness", "multi-backtest"]


@pytest.mark.parametrize("command", COMMANDS)
def test_load_inputs_receives_the_three_xact_items(
    command: str, tmp_path: Path, received: list[tuple[SupplementalDividend, ...]]
) -> None:
    runner.invoke(cli.app, _argv(command, tmp_path))
    assert len(received) == 1
    assert {(i.symbol, i.ex_date, i.amount) for i in received[0]} == EXPECTED
    assert len(received[0]) == 3


@pytest.mark.parametrize("command", COMMANDS)
def test_typo_in_the_symbol_fails_the_command(
    command: str,
    tmp_path: Path,
    received: list[tuple[SupplementalDividend, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = tmp_path / "supp.yaml"
    bad.write_text(
        "dividends:\n"
        "  - {symbol: XACT-SVERIGE-TYPO, ex_date: 2010-06-08, amount: 1.5, source: s}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "DEFAULT_SUPPLEMENTAL_PATH", bad)
    res = runner.invoke(cli.app, _argv(command, tmp_path))
    assert res.exit_code != 0
    assert "unknown symbol XACT-SVERIGE-TYPO" in re.sub(r"\x1b\[[0-9;]*m", "", res.output)
    assert received == []


@pytest.mark.parametrize("command", COMMANDS)
def test_symbol_found_only_in_the_run_entries_is_accepted(
    command: str,
    tmp_path: Path,
    received: list[tuple[SupplementalDividend, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    only_run = tmp_path / "supp.yaml"
    only_run.write_text(
        "dividends:\n  - {symbol: AAA, ex_date: 2010-06-08, amount: 1.5, source: s}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "DEFAULT_SUPPLEMENTAL_PATH", only_run)
    runner.invoke(cli.app, _argv(command, tmp_path))
    assert [(i.symbol, i.amount) for i in received[0]] == [("AAA", D("1.5"))]
