from datetime import date
from pathlib import Path

import pytest

from tradingbot.data.universe import UniverseError, load_universe

EXAMPLE = Path("config/universe.example.yaml")


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "u.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_example_file_loads() -> None:
    entries = load_universe(EXAMPLE)
    assert len(entries) == 2
    assert entries[0].source_symbol == "XACT30.ST"


def test_source_symbol_defaults_to_symbol(tmp_path: Path) -> None:
    p = write(
        tmp_path,
        "instruments:\n  - {symbol: EUNL, isin: IE00B4L5Y983, exchange: XETR, currency: EUR,"
        " benchmark: true}\n",
    )
    entry = load_universe(p)[0]
    assert entry.source_symbol == "EUNL"
    assert entry.benchmark
    assert entry.history_start is None


@pytest.mark.parametrize(
    "text",
    [
        "instruments:\n  - {symbol: A, isin: IE00B4L5Y984, exchange: XETR, currency: EUR}\n",
        "instruments:\n  - {symbol: A, isin: IE00B4L5Y983, exchange: XETR}\n",
        "instruments:\n  - {symbol: A, isin: IE00B4L5Y983, exchange: XETR, currency: EUR, x: 1}\n",
        "instruments:\n"
        "  - {symbol: A, isin: IE00B4L5Y983, exchange: XETR, currency: EUR}\n"
        "  - {symbol: B, isin: IE00B4L5Y983, exchange: XETR, currency: EUR}\n",
        "not: valid\n",
    ],
)
def test_invalid_files_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(UniverseError):
        load_universe(write(tmp_path, text))


def test_real_universe_loads() -> None:
    entries = load_universe(Path("config/universe.yaml"))
    assert [e.instrument.symbol for e in entries if e.benchmark] == ["EUNL"]
    assert {e.instrument.symbol: e.history_start for e in entries if e.history_start} == {
        "XMEU": date(2009, 1, 2),
        "VOLV-B": date(2008, 1, 2),
    }


@pytest.mark.parametrize("flags", [("false", "false"), ("true", "true")])
def test_exactly_one_benchmark(tmp_path: Path, flags: tuple[str, str]) -> None:
    p = write(
        tmp_path,
        "instruments:\n"
        f"  - {{symbol: A, isin: IE00B4L5Y983, exchange: XETR, currency: EUR,"
        f" benchmark: {flags[0]}}}\n"
        f"  - {{symbol: B, isin: SE0001493776, exchange: XSTO, currency: SEK,"
        f" benchmark: {flags[1]}}}\n",
    )
    with pytest.raises(UniverseError, match="exactly one benchmark"):
        load_universe(p)


def test_history_start_parsed(tmp_path: Path) -> None:
    p = write(
        tmp_path,
        "instruments:\n  - {symbol: A, isin: IE00B4L5Y983, exchange: XETR, currency: EUR,"
        " benchmark: true, history_start: 2009-01-02}\n",
    )
    assert load_universe(p)[0].history_start == date(2009, 1, 2)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(UniverseError):
        load_universe(tmp_path / "nope.yaml")
