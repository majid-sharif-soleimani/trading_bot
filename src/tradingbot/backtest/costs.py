"""Pure cost model for backtest fills: slippage, commission and FX conversion into SEK.

Conventions:
- Slippage is embedded in the (unrounded) fill price; `slippage_cost` is informational.
- Every cash component is rounded once to 0.01 with ROUND_HALF_UP; totals are sums
  of rounded parts. Cost fields are magnitudes >= 0, net cash fields are signed.
- Commission is charged in the trade currency, the FX fee in SEK.
- FX date rule (enforced by the engine, T2.4): a fill at the open of day D uses the
  fixing for D (`fx_rate(..., on=D)`); decisions for D use D-1 rates only.

No database, clock or broker access.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, NamedTuple

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from tradingbot.domain.side import Side
from tradingbot.yamlio import decimal_yaml_loader

_CENT = Decimal("0.01")
_ZERO_CENT = Decimal("0.00")
_ONE = Decimal(1)
_BPS = Decimal(10000)
_BASE = "SEK"


def _no_float(v: Any) -> Any:
    if isinstance(v, float | bool):
        raise ValueError("use a Decimal, int or str, not float or bool")
    return v


StrictDec = Annotated[Decimal, BeforeValidator(_no_float), Field(allow_inf_nan=False)]
_STRICT = ConfigDict(extra="forbid", frozen=True)
_MIC = Field(pattern=r"^[A-Z]{4}$")


class CommissionRule(BaseModel):
    """round2(min(max(rate*N, minimum), max_rate*N)); the cap overrides the minimum."""

    model_config = _STRICT
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    rate: Annotated[StrictDec, Field(ge=0, lt=1)]
    minimum: Annotated[StrictDec, Field(ge=0)]
    max_rate: Annotated[StrictDec, Field(gt=0)] | None = None


class SlippageConfig(BaseModel):
    model_config = _STRICT
    default_bps: Annotated[StrictDec, Field(ge=0, lt=10000)]
    per_mic: dict[Annotated[str, _MIC], Annotated[StrictDec, Field(ge=0, lt=10000)]] = {}


class FxFeeConfig(BaseModel):
    """FX conversion fee into SEK: round2(max(rate*sek_equiv, minimum_sek))."""

    model_config = _STRICT
    rate: Annotated[StrictDec, Field(ge=0, lt=1)]
    minimum_sek: Annotated[StrictDec, Field(ge=0)]


class CostConfig(BaseModel):
    """Per-MIC commission rules, slippage and FX fee.

    `default_commission` applies only to MICs without their own rule, and only when the
    trade currency matches the default rule's currency (otherwise `fill_costs` raises).
    """

    model_config = _STRICT
    commission: dict[Annotated[str, _MIC], CommissionRule]
    default_commission: CommissionRule | None = None
    slippage: SlippageConfig
    fx: FxFeeConfig

    @model_validator(mode="after")
    def _known_mics(self) -> "CostConfig":
        unknown = sorted(set(self.slippage.per_mic) - set(self.commission))
        if unknown and self.default_commission is None:
            raise ValueError(f"slippage for MICs without a commission rule: {unknown}")
        return self

    def rule_for(self, mic: str) -> CommissionRule:
        rule = self.commission.get(mic, self.default_commission)
        if rule is None:
            raise ValueError(f"no commission rule for MIC {mic!r} and no default")
        return rule

    def bps_for(self, mic: str) -> Decimal:
        return self.slippage.per_mic.get(mic, self.slippage.default_bps)


class _CostsFile(BaseModel):
    model_config = _STRICT
    costs: CostConfig


class CostConfigError(ValueError):
    """The cost config file could not be read or parsed; names only the basename."""


def load_cost_config(path: Path) -> CostConfig:
    """Load the `costs:` section of a YAML file; YAML floats parse as exact Decimals."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CostConfigError(f"{path.name}: cannot read file: {type(exc).__name__}") from None
    try:
        data = yaml.load(text, Loader=decimal_yaml_loader())
    except yaml.YAMLError as exc:
        raise CostConfigError(f"{path.name}: invalid YAML: {exc}") from None
    return _CostsFile.model_validate(data or {}).costs


class NoProceedsError(ValueError):
    """A SELL that would yield no proceeds: net SEK after commission and FX fee is <= 0."""


class FxConversion(NamedTuple):
    sek_equiv: Decimal
    fee: Decimal


@dataclass(frozen=True, slots=True)
class FillCosts:
    """Cost breakdown of one fill. Amounts in the trade currency unless noted.

    - fill_price: ref_price adjusted for slippage, unrounded.
    - notional / ref_notional: round2(qty * fill_price) / round2(qty * ref_price).
    - slippage_cost: |notional - ref_notional|, informational (already in fill_price).
    - commission: in commission_currency (the trade currency), magnitude >= 0.
    - converted_ccy: notional + commission for BUY, notional - commission for SELL.
    - sek_equiv: converted_ccy in SEK; equals converted_ccy for SEK trades.
    - fx_fee: SEK, magnitude >= 0; 0.00 for SEK trades.
    - net_cash: signed cash per currency (outflow < 0). SEK trade: {"SEK"}; otherwise
      {trade currency: 0.00, "SEK"}. Read-only, so FillCosts is deliberately unhashable.
    """

    side: Side
    quantity: Decimal
    currency: str
    ref_price: Decimal
    fill_price: Decimal
    notional: Decimal
    ref_notional: Decimal
    slippage_cost: Decimal
    commission: Decimal
    commission_currency: str
    converted_ccy: Decimal
    sek_equiv: Decimal
    fx_fee: Decimal
    net_cash: Mapping[str, Decimal]

    __hash__ = None  # type: ignore[assignment]

    @property
    def net_sek(self) -> Decimal:
        return self.net_cash[_BASE]


def _round2(x: Decimal) -> Decimal:
    return x.quantize(_CENT, rounding=ROUND_HALF_UP)


def _positive_dec(name: str, v: object) -> Decimal:
    if not isinstance(v, Decimal) or not v.is_finite() or v <= 0:
        raise ValueError(f"{name} must be a finite Decimal > 0, got {v!r}")
    return v


def _quantity(v: object) -> Decimal:
    if isinstance(v, bool):
        raise ValueError("quantity must not be bool")
    if isinstance(v, int):
        q = Decimal(v)
    elif isinstance(v, Decimal) and v.is_finite() and v.as_tuple().exponent == 0:
        q = v
    else:
        raise ValueError(f"quantity must be a positive integer, got {v!r}")
    if q <= 0:
        raise ValueError(f"quantity must be positive, got {v!r}")
    return q


def fx_conversion(amount_ccy: Decimal, rate: Decimal, cfg: FxFeeConfig) -> FxConversion:
    """Convert a non-negative amount into SEK at `rate` (SEK per unit) and price the fee."""
    if not isinstance(amount_ccy, Decimal) or not amount_ccy.is_finite() or amount_ccy < 0:
        raise ValueError(f"amount must be a finite Decimal >= 0, got {amount_ccy!r}")
    rate = _positive_dec("fx rate", rate)
    # Fixed context: results must not depend on the caller's decimal context.
    with localcontext(Context(prec=28)):
        sek = _round2(amount_ccy * rate)
        fee = _round2(max(cfg.rate * sek, cfg.minimum_sek))
    return FxConversion(sek, fee)


def fill_costs(
    side: Side,
    *,
    quantity: int | Decimal,
    ref_price: Decimal,
    mic: str,
    currency: str,
    fx_rate_sek: Decimal | None,
    cfg: CostConfig,
) -> FillCosts:
    """Price one fill. `fx_rate_sek` is SEK per 1 unit of `currency` (see FX date rule)."""
    if not isinstance(side, Side):
        raise ValueError(f"side must be a Side, got {side!r}")
    qty = _quantity(quantity)
    ref = _positive_dec("ref_price", ref_price)
    fx = _positive_dec("fx_rate_sek", fx_rate_sek)
    rule = cfg.rule_for(mic)
    if rule.currency != currency:
        raise ValueError(f"{mic} trades in {rule.currency}, not {currency}")
    if currency == _BASE and fx != _ONE:
        raise ValueError(f"fx rate for a {_BASE} trade must be 1, got {fx}")

    sign = _ONE if side is Side.BUY else -_ONE
    # Fixed context: results must not depend on the caller's decimal context.
    with localcontext(Context(prec=28)):
        fill = ref * (_ONE + sign * cfg.bps_for(mic) / _BPS)
        notional = _round2(qty * fill)
        ref_notional = _round2(qty * ref)
        raw = max(rule.rate * notional, rule.minimum)
        if rule.max_rate is not None:
            raw = min(raw, rule.max_rate * notional)
        commission = _round2(raw)
        converted = notional + sign * commission
    if converted <= 0:
        raise NoProceedsError(f"commission {commission} leaves no proceeds on notional {notional}")

    if currency == _BASE:
        sek, fee = converted, _ZERO_CENT
        net: dict[str, Decimal] = {_BASE: -sign * sek}
    else:
        sek, fee = fx_conversion(converted, fx, cfg.fx)
        net = {currency: _ZERO_CENT, _BASE: -sign * sek - fee}

    if side is Side.SELL and net[_BASE] <= 0:
        raise NoProceedsError(f"costs leave no proceeds: net {net[_BASE]} SEK on {notional}")

    return FillCosts(
        side=side,
        quantity=qty,
        currency=currency,
        ref_price=ref,
        fill_price=fill,
        notional=notional,
        ref_notional=ref_notional,
        slippage_cost=abs(notional - ref_notional),
        commission=commission,
        commission_currency=rule.currency,
        converted_ccy=converted,
        sek_equiv=sek,
        fx_fee=fee,
        net_cash=MappingProxyType(net),
    )
