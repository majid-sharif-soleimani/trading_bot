"""Universe file: the instruments to sync, loaded from YAML.

`source_symbol` (the Yahoo ticker) lives in config only, not in the database:
it is a data-vendor detail, and the sync always receives it from the universe file.
"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from tradingbot.domain.market import Instrument

DEFAULT_UNIVERSE_PATH = Path("config/universe.yaml")


class UniverseError(ValueError):
    """The universe file is missing, malformed or contains an invalid instrument."""


@dataclass(frozen=True)
class UniverseEntry:
    instrument: Instrument
    source_symbol: str
    history_start: date | None = None  # bars before this date are not stored (bad vendor data)
    benchmark: bool = False


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str
    isin: str
    exchange: str
    currency: str
    source_symbol: str | None = None
    history_start: date | None = None
    benchmark: bool = False


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruments: list[_Entry]


def load_universe(path: Path) -> list[UniverseEntry]:
    if not path.is_file():
        raise UniverseError(f"universe file not found: {path.name}")
    try:
        with path.open(encoding="utf-8") as fh:
            parsed = _File.model_validate(yaml.safe_load(fh) or {})
    except (yaml.YAMLError, ValidationError) as exc:
        raise UniverseError(f"invalid universe file {path.name}: {exc}") from exc
    entries: list[UniverseEntry] = []
    for e in parsed.instruments:
        try:
            inst = Instrument(e.symbol, e.isin, e.exchange, e.currency)
        except ValueError as exc:
            raise UniverseError(f"invalid instrument {e.symbol!r}: {exc}") from exc
        entries.append(
            UniverseEntry(inst, e.source_symbol or e.symbol, e.history_start, e.benchmark)
        )
    for label, keys in (
        ("ISIN", [x.instrument.isin for x in entries]),
        ("symbol/exchange", [(x.instrument.symbol, x.instrument.exchange) for x in entries]),
    ):
        if len(set(keys)) != len(keys):
            raise UniverseError(f"duplicate {label} in universe")
    benchmarks = sum(1 for x in entries if x.benchmark)
    if benchmarks != 1:
        raise UniverseError(f"universe must mark exactly one benchmark, found {benchmarks}")
    return entries
