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
        "instruments:\n  - {symbol: EUNL, isin: IE00B4L5Y983, exchange: XETR, currency: EUR}\n",
    )
    assert load_universe(p)[0].source_symbol == "EUNL"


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


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(UniverseError):
        load_universe(tmp_path / "nope.yaml")
