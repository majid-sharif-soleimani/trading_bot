"""Trader configuration: load, validate and resolve budget allocations over time."""

import re
from collections.abc import Collection
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from tradingbot.strategies.registry import build_strategy
from tradingbot.yamlio import decimal_yaml_loader

_STRICT = ConfigDict(extra="forbid")
_ID_RE = r"^[a-z0-9][a-z0-9_-]{0,31}$"  # ledger trader_id is String(64); this is stricter
_SYMBOL_RE = r"^[A-Z0-9][A-Z0-9._-]{0,31}$"
_ZERO = Decimal(0)
UNALLOCATED = "unallocated"  # reserved ledger id for capital that no trader owns
SYSTEM = "system"  # reserved: the report row for all capital


class TraderConfigError(ValueError):
    """Invalid trader configuration; the message names the file, trader and field."""


def _no_float(v: Any) -> Any:
    if isinstance(v, (float, bool)):
        raise ValueError("budget_share must be a decimal number, not a float or bool")
    return v


def _check_share(v: Decimal) -> Decimal:
    if not v.is_finite() or v < 0 or v > 1:
        raise ValueError("must be within [0, 1]")
    exp = v.normalize().as_tuple().exponent  # trailing zeros do not count
    if isinstance(exp, int) and exp < -6:
        raise ValueError("must have at most 6 decimal places")
    return v


BudgetShare = Annotated[Decimal, BeforeValidator(_no_float), AfterValidator(_check_share)]


class Allocation(BaseModel):
    """A budget share that applies from a date until the next allocation."""

    model_config = _STRICT
    from_: date = Field(alias="from")
    budget_share: BudgetShare


class TraderConfig(BaseModel):
    model_config = _STRICT
    id: str = Field(pattern=_ID_RE)
    strategy: str
    params: dict[str, Any] = {}
    universe: list[str]
    schedule: Literal["daily", "weekly", "monthly"]
    budget_share: BudgetShare | None = None
    allocations: list[Allocation] | None = None
    approval: Literal["auto", "manual"]
    account: str = Field(min_length=1)
    enabled: bool

    @field_validator("allocations")
    @classmethod
    def _allocations(cls, v: list[Allocation] | None) -> list[Allocation] | None:
        if v is None:
            return v
        if not v:
            raise ValueError("must not be empty")
        days = [a.from_ for a in v]
        if len(set(days)) != len(days):
            raise ValueError("duplicate from dates")
        if days != sorted(days):
            raise ValueError("from dates must be strictly ascending")
        return v

    @field_validator("universe")
    @classmethod
    def _universe(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("must not be empty")
        if len(set(v)) != len(v):
            raise ValueError("duplicate symbols")
        bad = [x for x in v if not re.fullmatch(_SYMBOL_RE, x)]
        if bad:
            raise ValueError(f"invalid symbols {bad}")
        return v

    @field_validator("id")
    @classmethod
    def _reserved(cls, v: str) -> str:
        if v in (UNALLOCATED, SYSTEM):
            raise ValueError(f"{v!r} is reserved")
        return v

    @model_validator(mode="after")
    def _check(self) -> "TraderConfig":
        if (self.budget_share is None) == (self.allocations is None):
            raise ValueError("give exactly one of budget_share and allocations")
        try:
            build_strategy(self.strategy, self.params, self.universe)
        except ValidationError as exc:
            detail = ", ".join(
                f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()
            )
            raise ValueError(f"params for strategy {self.strategy!r}: {detail}") from None
        except ValueError as exc:
            raise ValueError(f"strategy {self.strategy!r}: {exc}") from None
        return self


def budget_share_on(trader: TraderConfig, day: date) -> Decimal:
    """BudgetShare in force on `day`: latest allocation with from <= day, else 0."""
    if trader.allocations is None:
        assert trader.budget_share is not None
        return trader.budget_share
    share = _ZERO
    for a in trader.allocations:
        if a.from_ <= day:
            share = a.budget_share
    return share


class TradersFile(BaseModel):
    model_config = _STRICT
    traders: list[TraderConfig]

    @model_validator(mode="after")
    def _check(self) -> "TradersFile":
        ids = [t.id for t in self.traders]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate trader ids: {dupes}")
        enabled = [t for t in self.traders if t.enabled]
        days = {a.from_ for t in enabled for a in t.allocations or []}
        # All-time shares are included at every change point; with none, check the fixed total.
        for day in sorted(days) or [date.min]:
            total = sum((budget_share_on(t, day) for t in enabled), _ZERO)
            if total > 1:
                when = f" on {day}" if days else ""
                raise ValueError(f"budget_share of enabled traders sums to {total}{when}, above 1")
        return self

    def traders_on(self, day: date) -> list[tuple[TraderConfig, Decimal]]:
        """All enabled traders with their share on decision date `day` (0 = all cash)."""
        return [(t, budget_share_on(t, day)) for t in self.traders if t.enabled]

    def active_on(self, day: date) -> list[tuple[TraderConfig, Decimal]]:
        """Enabled traders with a positive share on `day`, in file order."""
        return [(t, s) for t, s in self.traders_on(day) if s > 0]


def _label(raw: Any, index: int) -> str:
    if isinstance(raw, dict) and isinstance(raw.get("id"), str) and raw["id"]:
        return f"trader {raw['id']!r}"
    return f"trader #{index}"


def _format(err: ValidationError, raws: list[Any]) -> list[str]:
    msgs = []
    for e in err.errors():
        loc = e["loc"]
        msg = e["msg"].removeprefix("Value error, ")
        if len(loc) >= 2 and loc[0] == "traders" and isinstance(loc[1], int):
            field = ".".join(str(x) for x in loc[2:]) or "(trader)"
            msgs.append(f"{_label(raws[loc[1]], loc[1])}: {field}: {msg}")
        else:
            msgs.append(f"{'.'.join(str(x) for x in loc) or '(file)'}: {msg}")
    return msgs


def load_traders(path: Path, known_symbols: Collection[str] | None = None) -> TradersFile:
    """Load and validate a traders YAML file; floats are parsed as exact Decimals."""
    name = path.name
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TraderConfigError(f"{name}: file not found") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise TraderConfigError(f"{name}: cannot read file: {type(exc).__name__}") from None
    try:
        data = yaml.load(text, Loader=decimal_yaml_loader())
    except yaml.YAMLError as exc:
        raise TraderConfigError(f"{name}: invalid YAML: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("traders"), list):
        raise TraderConfigError(f"{name}: top level must be a mapping with a 'traders' list")
    raws = data["traders"]
    notmaps = [f"#{i}" for i, r in enumerate(raws) if not isinstance(r, dict)]
    if notmaps:
        raise TraderConfigError(f"{name}: trader entries {notmaps} must be mappings")
    try:
        parsed = TradersFile.model_validate(data)
    except ValidationError as exc:
        problems = _format(exc, raws)
        raise TraderConfigError(f"{name}: " + "; ".join(problems)) from None
    if known_symbols is not None:
        known = set(known_symbols)
        problems = [
            f"trader {t.id!r}: universe: unknown symbols {unknown}"
            for t in parsed.traders
            if (unknown := [s for s in t.universe if s not in known])
        ]
        if problems:
            raise TraderConfigError(f"{name}: " + "; ".join(problems))
    return parsed
