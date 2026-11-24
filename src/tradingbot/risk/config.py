"""Risk configuration: limits for the risk rules, strict Decimal fields."""

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from tradingbot.yamlio import decimal_yaml_loader

SYMBOL_RE = r"^[A-Z0-9][A-Z0-9._-]{0,31}$"


class RiskConfigError(ValueError):
    """Invalid risk configuration; the message names the file basename and field."""


def _no_float(v: Any) -> Any:
    if isinstance(v, float | bool):
        raise ValueError("use a decimal number, not a float or bool")
    return v


def _check_fraction(v: Decimal) -> Decimal:
    if not v.is_finite() or v <= 0 or v > 1:
        raise ValueError("must be within (0, 1]")
    exp = v.normalize().as_tuple().exponent  # trailing zeros do not count
    if isinstance(exp, int) and exp < -6:
        raise ValueError("must have at most 6 decimal places")
    return v


Fraction = Annotated[Decimal, BeforeValidator(_no_float), AfterValidator(_check_fraction)]
Symbol = Annotated[str, Field(pattern=SYMBOL_RE)]


class RiskConfig(BaseModel):
    """All fields are fractions in (0, 1]; see docs/design/risk.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    trader_max_drawdown: Fraction
    system_max_drawdown: Fraction
    max_symbol_weight: Fraction
    symbol_weight_caps: dict[Symbol, Fraction] = {}
    max_symbol_capital_share: Fraction
    max_cost_share: Fraction
    max_order_share: Fraction = Decimal("0.5")


class _RiskFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    risk: RiskConfig


def _strict_loader() -> type[yaml.SafeLoader]:
    """Decimal loader that also rejects duplicate mapping keys."""

    class _Loader(decimal_yaml_loader()):  # type: ignore[misc]
        def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> Any:
            seen: set[Any] = set()
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"duplicate key {key!r}", key_node.start_mark
                    )
                seen.add(key)
            return super().construct_mapping(node, deep=deep)

    return _Loader


def load_risk_config(path: Path) -> RiskConfig:
    """Load the `risk:` section of a YAML file; YAML floats parse as exact Decimals."""
    name = path.name
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RiskConfigError(f"{name}: cannot read file: {type(exc).__name__}") from None
    try:
        data = yaml.load(text, Loader=_strict_loader())
    except yaml.YAMLError as exc:
        raise RiskConfigError(f"{name}: invalid YAML: {exc}") from None
    try:
        return _RiskFile.model_validate(data or {}).risk
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(x) for x in e['loc']) or '(file)'}: "
            + e["msg"].removeprefix("Value error, ")
            for e in exc.errors()
        ]
        raise RiskConfigError(f"{name}: " + "; ".join(problems)) from None
