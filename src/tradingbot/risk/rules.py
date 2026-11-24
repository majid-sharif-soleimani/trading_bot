"""Pure risk rules 1-9 (docs/design/risk.md); no database, broker or clock.

Two stages: `check_targets` on trader weights before sizing, `check_orders` on the
coordinator's net orders after netting. Both re-apply rules 1, 2 (no orders) and 4
(liquidate to cash: sells only).
See `OrderCheck` for what the caller does with each kind of order outcome.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Context, Decimal, localcontext
from enum import Enum
from fractions import Fraction
from types import MappingProxyType
from typing import TypeGuard

from tradingbot.backtest.costs import CostConfig, NoProceedsError, fill_costs
from tradingbot.coordinator.plan import NetOrder, Plan
from tradingbot.domain.side import Side
from tradingbot.risk.config import SYMBOL_RE, RiskConfig
from tradingbot.strategies.base import TargetPortfolio, _exact_sum

_ZERO = Decimal(0)
_ONE = Decimal(1)
_CENT = Decimal("0.01")
_RATIO = Decimal("0.00000001")  # drawdowns, cost shares and cap amounts in details: 8 dp
_WEIGHT = Decimal("0.000001")  # weights scaled by the capital cap: 6 dp
# Directed rounding for the capital cap: far more digits than any NAV, and never permissive.
_UP = Context(prec=100, rounding=ROUND_CEILING)
_DOWN = Context(prec=100, rounding=ROUND_FLOOR)
_SEK = "SEK"


class RiskRule(Enum):
    KILL_SWITCH = 1
    SYSTEM_HEALTH = 2
    TRADER_DRAWDOWN = 3
    SYSTEM_DRAWDOWN = 4
    SYMBOL_CAP = 5
    LONG_ONLY = 6
    COST_FILTER = 7
    ORDER_SIZE = 8
    IDEMPOTENCY = 9


class RiskAction(Enum):
    HALTED = "HALTED"
    DISABLED = "DISABLED"
    TRIMMED = "TRIMMED"
    REJECTED = "REJECTED"
    DROPPED = "DROPPED"
    ALERT = "ALERT"


def _s(value: Decimal) -> str:
    """Canonical decimal string: no exponent, no trailing zeros ("2000", "0.25")."""
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "0") else text


def _ratio(value: Decimal) -> str:
    return _s(value.quantize(_RATIO, ROUND_HALF_UP))


@dataclass(frozen=True)
class RiskDecision:
    """One rejection, adjustment, halt or alert; becomes a risk_log row."""

    __hash__ = None  # type: ignore[assignment]  # holds a mapping, like TargetPortfolio

    rule: RiskRule
    action: RiskAction
    trader_id: str | None
    symbol: str | None
    reason: str
    details: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in self.details.items()):
            raise ValueError("details must map str to str")
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))


def _decide(
    rule: RiskRule,
    action: RiskAction,
    reason: str,
    trader_id: str | None = None,
    symbol: str | None = None,
    **details: str,
) -> RiskDecision:
    return RiskDecision(rule, action, trader_id, symbol, reason, details)


def _is_finite(value: object) -> TypeGuard[Decimal]:
    return isinstance(value, Decimal) and value.is_finite()


def _finite(name: str, value: object) -> Decimal:
    if not _is_finite(value):
        raise ValueError(f"{name} must be a finite Decimal, got {value!r}")
    return value


def _check_index(owner: str, nav: object, nav_peak: object) -> None:
    n, peak = _finite(f"nav of {owner}", nav), _finite(f"nav_peak of {owner}", nav_peak)
    if peak <= 0 or not _ZERO <= n <= peak:
        raise ValueError(f"{owner} needs nav_peak > 0 and 0 <= nav <= nav_peak")


def _drawdown(nav: Decimal, nav_peak: Decimal) -> Decimal:
    with localcontext(Context(prec=28)):
        return _ONE - nav / nav_peak


@dataclass(frozen=True)
class SystemStatus:
    """Health flags and the system performance index (time-weighted, no capital flows).

    `system_tripped` is the rule 4 latch, kept by the caller: once set, rule 4 stays active
    even when the drawdown recovers.
    """

    kill_switch: bool
    reconciliation_ok: bool
    data_complete: bool
    broker_connected: bool
    nav: Decimal
    nav_peak: Decimal
    system_tripped: bool = False

    def __post_init__(self) -> None:
        _check_index("system", self.nav, self.nav_peak)
        if not isinstance(self.system_tripped, bool):  # e.g. None from storage
            raise ValueError(f"system_tripped must be a bool, got {self.system_tripped!r}")


@dataclass(frozen=True)
class TraderRiskInput:
    """Raw weights (re-validated by rule 6) and the trader's performance index.

    `nav` and `nav_peak` are the index. `nav_sek` is the unrounded account value in SEK,
    the same budget the coordinator sizes with; `check_targets` validates it after the
    halt rules.
    """

    __hash__ = None  # type: ignore[assignment]  # holds a mapping

    trader_id: str
    weights: Mapping[str, Decimal]
    nav: Decimal
    nav_peak: Decimal
    nav_sek: Decimal
    disabled: bool = False  # tripped earlier; re-enabling is an owner action

    def __post_init__(self) -> None:
        if not isinstance(self.trader_id, str) or not self.trader_id:
            raise ValueError("trader_id must be a non-empty str")
        _check_index(f"trader {self.trader_id}", self.nav, self.nav_peak)
        object.__setattr__(self, "weights", MappingProxyType(dict(self.weights)))


@dataclass(frozen=True)
class TargetCheck:
    """Outcome of the target stage.

    While halted (rules 1, 2) or liquidating (rule 4), rule 3 still runs so drawdown trips
    are recorded (`newly_disabled` and DISABLED decisions), but rules 6 and 5, including
    the capital cap, are not run. Halted: `targets` is empty, nothing is traded.
    Liquidating: every trader has an all-cash target. Never both.

    `system_trip`: the caller must set the rule 4 latch. True while rule 4 is active and
    every rule 2 flag is healthy, whatever the kill switch. False never clears a latch.
    """

    halted: bool
    liquidate: bool
    system_trip: bool
    targets: Mapping[str, TargetPortfolio]  # empty when halted
    newly_disabled: frozenset[str]  # reported even when halted
    decisions: tuple[RiskDecision, ...]

    def __post_init__(self) -> None:
        if self.halted and self.liquidate:
            raise ValueError("halted and liquidate are mutually exclusive")


@dataclass(frozen=True)
class ApprovedOrder:
    net_order: NetOrder  # a clipped SELL has fewer shares than the plan's net order
    key: str


@dataclass(frozen=True)
class OrderCheck:
    """Outcome of the order stage.

    - approved: send these market orders. A SELL above the order cap (rule 8) is clipped:
      its quantity is below the plan's. Split the trader orders with `hold_back`; the
      held-back rest joins the next run, with a new run key.
    - dropped: not sent, internal crosses kept (rule 7 drop, rule 8 reject): pass
      `Execution` with executed_quantity 0 to `attribute`. A clipped SELL dropped by rule 7
      is listed with its original, unclipped quantity.
    - already_sent: rule 9, the key was sent before. Not sent again; the caller
      reconciles with the broker's real fill (attribute with the real executed
      quantity, or skip if already attributed), never with 0. Carries the plan's unclipped
      net quantity, although fewer shares may have been sent if the SELL was clipped.
    - blocked_symbols: rule 6 violations; no market order AND no internal crossing. The
      caller excludes these symbols' trader orders from attribution; holdings stay. A
      blocked symbol whose key was already sent is also in already_sent, which takes
      precedence for reconciliation.
    - halted: nothing is sent or attributed this run (rules 1, 2, or a buy while rule 4
      is active, which is a caller bug); the decisions explain why. Sells under rule 4
      are not halted, although its HALTED decision is logged. A halt does not
      cancel reconciliation of keys already sent: the caller handles that outside the
      risk check.
    """

    halted: bool
    approved: tuple[ApprovedOrder, ...]
    dropped: tuple[NetOrder, ...]
    already_sent: tuple[ApprovedOrder, ...]
    blocked_symbols: frozenset[str]
    decisions: tuple[RiskDecision, ...]


def _halt_decisions(status: SystemStatus) -> list[RiskDecision]:
    """Rules 1 and 2: no orders at all."""
    halted = RiskAction.HALTED
    out: list[RiskDecision] = []
    if status.kill_switch:
        out.append(_decide(RiskRule.KILL_SWITCH, halted, "kill switch active"))
    health = (
        (status.reconciliation_ok, "reconciliation_ok", "reconciliation showed a difference"),
        (status.data_complete, "data_complete", "market data is incomplete"),
        (status.broker_connected, "broker_connected", "broker connection is down"),
    )
    for ok, flag, why in health:
        if not ok:
            out.append(_decide(RiskRule.SYSTEM_HEALTH, halted, f"system health: {why}", flag=flag))
    return out


def _system_drawdown(status: SystemStatus, config: RiskConfig) -> list[RiskDecision]:
    """Rule 4: empty unless active (latched, or drawdown strictly past the limit)."""
    dd, limit = _drawdown(status.nav, status.nav_peak), config.system_max_drawdown
    if status.system_tripped:
        reason = f"system halt latched, drawdown {_ratio(dd)}, limit {_s(limit)}"
    elif dd > limit:
        reason = f"system drawdown {_ratio(dd)} past limit {_s(limit)}"
    else:
        return []
    # Two rows on purpose: the halt itself, and an alert that T3.5b notifies on.
    return [
        _decide(
            RiskRule.SYSTEM_DRAWDOWN,
            action,
            reason,
            drawdown=_ratio(dd),
            max_drawdown=_s(limit),
            nav=_s(status.nav),
            nav_peak=_s(status.nav_peak),
            latched="true" if status.system_tripped else "false",
        )
        for action in (RiskAction.HALTED, RiskAction.ALERT)
    ]


def _require_holders(
    traders: Sequence[TraderRiskInput], held_sek: Mapping[str, Mapping[str, Decimal]]
) -> None:
    """A liquidation must cover every holder; anything but an exact zero counts as held.

    A holder absent from both `traders` and `held_sek` cannot be seen here: covering every
    holder is the caller's responsibility (T3.6c tests coverage against the ledger).
    """
    for t in traders:
        if t.trader_id not in held_sek:
            raise ValueError(f"held_sek has no entry for trader {t.trader_id}")
    ids = {t.trader_id for t in traders}
    missing = [
        tid
        for tid, values in held_sek.items()
        if tid not in ids
        and not all(isinstance(v, Decimal) and v.is_zero() for v in values.values())
    ]
    if missing:
        raise ValueError(f"liquidation needs every holder in traders, missing {sorted(missing)}")


def _liquidation_buys(plan: Plan) -> list[RiskDecision]:
    """Rule 4 allows no buy: trader deltas (netting may hide them) and market orders.

    Malformed deltas are skipped; `_validate_inputs` raises on them when nothing halts.
    """
    rule, rejected = RiskRule.SYSTEM_DRAWDOWN, RiskAction.REJECTED
    out: list[RiskDecision] = []
    for o in plan.trader_orders:
        if _is_finite(o.delta) and o.delta > 0:
            reason = f"buy of {_s(o.delta)} while liquidating; no orders this run"
            out.append(_decide(rule, rejected, reason, o.trader_id, o.symbol, delta=_s(o.delta)))
    for n in plan.net_orders:
        if n.side is not Side.SELL:
            qty = _s(n.quantity) if _is_finite(n.quantity) else str(n.quantity)
            reason = f"market buy of {qty} while liquidating; no orders this run"
            out.append(_decide(rule, rejected, reason, None, n.symbol, net_quantity=qty))
    return out


def _trader_drawdown(t: TraderRiskInput, config: RiskConfig) -> RiskDecision | None:
    dd, limit = _drawdown(t.nav, t.nav_peak), config.trader_max_drawdown
    if not t.disabled and dd <= limit:
        return None
    why = "already disabled" if t.disabled else "newly disabled"
    reason = f"trader {why}, moves to cash: drawdown {_ratio(dd)}, limit {_s(limit)}"
    return _decide(
        RiskRule.TRADER_DRAWDOWN,
        RiskAction.DISABLED,
        reason,
        t.trader_id,
        drawdown=_ratio(dd),
        max_drawdown=_s(limit),
    )


def _long_only_problem(weights: Mapping[str, object]) -> str | None:
    for symbol, w in weights.items():
        if not isinstance(symbol, str) or not re.fullmatch(SYMBOL_RE, symbol):
            return f"invalid symbol {symbol!r}"
        if not isinstance(w, Decimal) or not w.is_finite():
            return f"weight of {symbol} is not a finite Decimal: {w!r}"
        if w < 0:
            return f"negative weight {_s(w)} for {symbol}"
    try:
        total = _exact_sum(weights.values())  # type: ignore[arg-type]
    except ValueError:
        return "weights cannot be summed exactly"
    if total > _ONE:
        return f"weights sum to {_s(total)}, above 1"
    return None


def _amount_sek(name: str, value: object) -> Decimal:
    amount = _finite(name, value)
    if amount < 0:
        raise ValueError(f"{name} must be >= 0, got {amount}")
    return amount


def _validate_capital_inputs(
    traders: Sequence[TraderRiskInput],
    held_sek: Mapping[str, Mapping[str, Decimal]],
    capital_sek: Decimal,
) -> None:
    if _finite("capital_sek", capital_sek) <= 0:
        raise ValueError("capital_sek must be > 0")
    for t in traders:
        _amount_sek(f"nav_sek of {t.trader_id}", t.nav_sek)
        if t.trader_id not in held_sek:
            raise ValueError(f"held_sek has no entry for trader {t.trader_id}")
    for tid, values in held_sek.items():
        for symbol, value in values.items():
            if not isinstance(symbol, str) or not re.fullmatch(SYMBOL_RE, symbol):
                raise ValueError(f"held_sek of {tid}: invalid symbol {symbol!r}")
            _amount_sek(f"held_sek of {tid} in {symbol}", value)


def _capital_cap(
    weights: dict[str, dict[str, Decimal]],
    nav_sek: Mapping[str, Decimal],
    held_sek: Mapping[str, Mapping[str, Decimal]],
    capital_sek: Decimal,
    config: RiskConfig,
) -> list[RiskDecision]:
    """Rule 5 on total capital: scales `weights` (trader -> symbol -> weight) in place.

    Holdings of every trader without an entry in `weights` count as held.
    """
    out: list[RiskDecision] = []
    limit = _DOWN.multiply(config.max_symbol_capital_share, capital_sek)
    for symbol in sorted({sym for w in weights.values() for sym in w}):
        held = planned = _ZERO
        for tid, values in held_sek.items():
            if tid not in weights:
                held = _UP.add(held, values.get(symbol, _ZERO))
        for tid, w in weights.items():
            planned = _UP.fma(w.get(symbol, _ZERO), nav_sek[tid], planned)
        if planned == 0 or _UP.add(held, planned) <= limit:
            continue
        # Log text rounds up, so it never contradicts the trim.
        held_text, planned_text = (_s(_UP.quantize(v, _RATIO)) for v in (held, planned))
        room = max(_ZERO, _DOWN.subtract(limit, held))
        for tid, w in weights.items():
            if symbol not in w:
                continue
            old = w.pop(symbol)
            new = _DOWN.quantize(_DOWN.divide(_DOWN.multiply(old, room), planned), _WEIGHT)
            if new > 0:
                w[symbol] = new
            reason = (
                f"weight {_s(old)} scaled to {_s(new)}: held {held_text} + planned {planned_text} "
                f"SEK above {_s(config.max_symbol_capital_share)} of capital = {_s(limit)}"
            )
            out.append(
                _decide(
                    RiskRule.SYMBOL_CAP,
                    RiskAction.TRIMMED,
                    reason,
                    tid,
                    symbol,
                    weight=_s(old),
                    scaled_weight=_s(new),
                    held_sek=held_text,
                    planned_sek=planned_text,
                    limit_sek=_s(limit),
                )
            )
    return out


def check_targets(
    status: SystemStatus,
    traders: Sequence[TraderRiskInput],
    config: RiskConfig,
    *,
    held_sek: Mapping[str, Mapping[str, Decimal]],
    capital_sek: Decimal,
) -> TargetCheck:
    """Rules 1-6 on trader targets before sizing. Excluded traders keep their holdings.

    `traders` are today's deciders. `held_sek` (trader -> symbol -> SEK value at the
    decision-day carried close and FX) covers every trader that holds anything, deciding
    or not, and has an entry (maybe empty) for each decider. Holdings of non-deciders and
    of traders rejected here count as held in the capital cap; other deciders' holdings
    are replaced by their target. SEK inputs are validated only after the halt check.

    Rules 1/2: halted, no targets. Otherwise, with rule 4 active: `liquidate`, an all-cash
    target for every trader. Then `traders` must include every holder in `held_sek` and
    each trader needs an entry there; a holder absent from both is the caller's
    responsibility (T3.6c tests coverage against the ledger).
    """
    ids = [t.trader_id for t in traders]
    if len(set(ids)) != len(ids):
        raise ValueError("trader ids must be unique")
    decisions = _halt_decisions(status)
    halted = bool(decisions)
    trip = _system_drawdown(status, config)
    decisions += trip
    liquidate = bool(trip) and not halted
    healthy = all(d.rule is not RiskRule.SYSTEM_HEALTH for d in decisions)
    if liquidate:
        _require_holders(traders, held_sek)
    elif not halted:
        _validate_capital_inputs(traders, held_sek, capital_sek)
    weights: dict[str, dict[str, Decimal]] = {}
    newly: set[str] = set()
    for t in traders:
        tid = t.trader_id
        disabled = _trader_drawdown(t, config)
        if disabled is not None:
            decisions.append(disabled)
            if not t.disabled:
                newly.add(tid)
            if not halted:
                weights[tid] = {}
            continue
        if halted:
            continue
        if liquidate:
            weights[tid] = {}
            continue
        problem = _long_only_problem(t.weights)
        if problem is not None:
            reason = f"target rejected, holdings kept: {problem}"
            decisions.append(_decide(RiskRule.LONG_ONLY, RiskAction.REJECTED, reason, tid))
            continue
        kept: dict[str, Decimal] = {}
        for symbol, w in t.weights.items():
            cap = config.symbol_weight_caps.get(symbol, config.max_symbol_weight)
            if w > cap:
                reason = f"weight {_s(w)} trimmed to cap {_s(cap)}"
                decisions.append(
                    _decide(
                        RiskRule.SYMBOL_CAP,
                        RiskAction.TRIMMED,
                        reason,
                        tid,
                        symbol,
                        weight=_s(w),
                        cap=_s(cap),
                    )
                )
                w = cap
            if w > 0:
                kept[symbol] = w
        weights[tid] = kept
    if not halted and not liquidate:  # otherwise the SEK inputs are not validated
        navs = {t.trader_id: t.nav_sek for t in traders}
        decisions += _capital_cap(weights, navs, held_sek, capital_sek, config)
    targets = {tid: TargetPortfolio(w) for tid, w in weights.items()}
    return TargetCheck(
        halted,
        liquidate,
        bool(trip) and healthy,
        MappingProxyType(targets),
        frozenset(newly),
        tuple(decisions),
    )


def _validate_inputs(
    plan: Plan,
    prices: Mapping[str, Decimal],
    fx: Mapping[str, Decimal],
    instruments: Mapping[str, tuple[str, str]],
    cost_config: CostConfig,
) -> None:
    """Missing or bad inputs for net-order symbols are caller bugs, not risk decisions.

    Zero-net symbols need none of these: rule 6 uses only holdings and deltas.
    """
    rows: set[tuple[str, str]] = set()
    sums: dict[str, Fraction] = {}  # exact, whatever the decimal context
    for o in plan.trader_orders:
        delta = _finite(f"delta of {o.trader_id} in {o.symbol}", o.delta)
        if (o.trader_id, o.symbol) in rows:
            raise ValueError(f"duplicate order of {o.trader_id} in {o.symbol}")
        rows.add((o.trader_id, o.symbol))
        sums[o.symbol] = sums.get(o.symbol, Fraction(0)) + Fraction(delta)
    seen: set[str] = set()
    for n in plan.net_orders:
        sym, q = n.symbol, n.quantity
        if sym in seen:
            raise ValueError(f"duplicate net order for {sym}")
        seen.add(sym)
        if not isinstance(q, Decimal) or not q.is_finite() or q <= 0 or q != int(q):
            raise ValueError(f"{sym}: net quantity must be a whole number > 0, got {q!r}")
        if sums.pop(sym, Fraction(0)) != Fraction(q if n.side is Side.BUY else -q):
            raise ValueError(f"{sym}: net {n.side.value} {q} differs from its trader deltas")
        for name, table in (("price", prices), ("fx", fx)):
            if sym not in table:
                raise ValueError(f"{sym}: missing {name}")
            if _finite(f"{sym}: {name}", table[sym]) <= 0:
                raise ValueError(f"{sym}: {name} must be > 0, got {table[sym]}")
        if sym not in instruments:
            raise ValueError(f"{sym}: missing instrument")
        mic, currency = instruments[sym]
        try:
            rule = cost_config.rule_for(mic)
        except ValueError as exc:
            raise ValueError(f"{sym}: {exc}") from None
        if rule.currency != currency:
            raise ValueError(f"{sym}: {mic} trades in {rule.currency}, not {currency}")
        if currency == _SEK and fx[sym] != _ONE:
            raise ValueError(f"{sym}: fx for a SEK instrument must be 1, got {fx[sym]}")
    if missing := sorted(s for s, total in sums.items() if total):
        raise ValueError(f"no net order for the trader deltas of {missing}")


def _blocked(
    plan: Plan, holdings: Mapping[str, Mapping[str, Decimal]]
) -> tuple[set[str], list[RiskDecision]]:
    """Rule 6 on every trader order (netted or not) and on every net sell."""
    blocked: set[str] = set()
    out: list[RiskDecision] = []
    rule, rejected = RiskRule.LONG_ONLY, RiskAction.REJECTED
    for o in plan.trader_orders:
        held = holdings.get(o.trader_id, {}).get(o.symbol, _ZERO)
        if o.symbol not in blocked and o.delta < -held:
            blocked.add(o.symbol)
            reason = f"trader delta {_s(o.delta)} would go short, holds {_s(held)}; symbol blocked"
            out.append(
                _decide(
                    rule, rejected, reason, o.trader_id, o.symbol, delta=_s(o.delta), held=_s(held)
                )
            )
    for n in plan.net_orders:
        if n.side is not Side.SELL or n.symbol in blocked:
            continue
        held = sum((h.get(n.symbol, _ZERO) for h in holdings.values()), _ZERO)
        if n.quantity > held:
            blocked.add(n.symbol)
            reason = f"net sell {_s(n.quantity)} above holdings {_s(held)}; symbol blocked"
            out.append(
                _decide(
                    rule,
                    rejected,
                    reason,
                    None,
                    n.symbol,
                    net_quantity=_s(n.quantity),
                    held_total=_s(held),
                )
            )
    return blocked, out


def _notional_sek(n: NetOrder, close: Decimal, rate: Decimal) -> Decimal:
    with localcontext(Context(prec=28)):
        return n.quantity * close * rate


def _order_size(
    n: NetOrder, close: Decimal, rate: Decimal, capital_sek: Decimal, config: RiskConfig
) -> tuple[Decimal, tuple[RiskDecision, ...]]:
    """Shares allowed by rule 8 (0 = rejected): above the limit a SELL is clipped, a BUY rejected.

    An oversized SELL always alerts: the exit is delayed, or does not happen.
    """
    notional = _notional_sek(n, close, rate)
    with localcontext(Context(prec=28)):
        limit = config.max_order_share * capital_sek
    if notional <= limit:
        return n.quantity, ()
    reason = (
        f"SEK notional {_s(notional)} above {_s(config.max_order_share)} of capital = {_s(limit)}"
    )
    details = {"notional_sek": _s(notional), "limit_sek": _s(limit)}
    allowed = _ZERO
    actions = [RiskAction.REJECTED]
    if n.side is Side.SELL:
        # exact, so the clipped notional is never above the limit
        allowed = Decimal(Fraction(limit) // (Fraction(close) * Fraction(rate)))
        actions.append(RiskAction.ALERT)
    if allowed:
        actions[0] = RiskAction.TRIMMED
        reason = f"sell of {_s(n.quantity)} clipped to {_s(allowed)}: {reason}"
        details |= {"net_quantity": _s(n.quantity), "clipped_quantity": _s(allowed)}
    return allowed, tuple(
        _decide(
            RiskRule.ORDER_SIZE,
            action,
            reason,
            None,
            n.symbol,
            **details,
        )
        for action in actions
    )


def _cost_filter(
    n: NetOrder,
    close: Decimal,
    rate: Decimal,
    notional: Decimal,
    instrument: tuple[str, str],
    cost_config: CostConfig,
    config: RiskConfig,
) -> tuple[RiskDecision, ...]:
    """BUYs only: exits are never dropped for cost, except a SELL with no proceeds (alert)."""
    mic, currency = instrument
    try:
        costs = fill_costs(
            n.side,
            quantity=n.quantity,
            ref_price=close,
            mic=mic,
            currency=currency,
            fx_rate_sek=rate,
            cfg=cost_config,
        )
    except NoProceedsError as exc:
        reason = f"sell not sent, cost estimate failed: {exc}"
        return tuple(
            _decide(RiskRule.COST_FILTER, action, reason, None, n.symbol)
            for action in (RiskAction.DROPPED, RiskAction.ALERT)
        )
    if n.side is Side.SELL:
        return ()
    sek_notional = notional.quantize(_CENT, ROUND_HALF_UP)
    if sek_notional <= 0:
        reason = f"SEK notional {_s(notional)} rounds to 0; cost share undefined"
        return (
            _decide(
                RiskRule.COST_FILTER,
                RiskAction.DROPPED,
                reason,
                None,
                n.symbol,
                notional_sek=_s(notional),
            ),
        )
    with localcontext(Context(prec=28)):
        cost = (costs.commission * rate).quantize(_CENT, ROUND_HALF_UP) + costs.fx_fee
        share = cost / sek_notional
    if share <= config.max_cost_share:
        return ()
    reason = (
        f"cost {_s(cost)} SEK is {_ratio(share)} of notional {_s(sek_notional)}, "
        f"above {_s(config.max_cost_share)}"
    )
    return (
        _decide(
            RiskRule.COST_FILTER,
            RiskAction.DROPPED,
            reason,
            None,
            n.symbol,
            cost_sek=_s(cost),
            notional_sek_rounded=_s(sek_notional),
            cost_share=_ratio(share),
            max_cost_share=_s(config.max_cost_share),
        ),
    )


def _idempotency(n: NetOrder, key: str, sent_keys: Collection[str]) -> RiskDecision | None:
    if key not in sent_keys:
        return None
    reason = f"order key {key} already sent"
    return _decide(RiskRule.IDEMPOTENCY, RiskAction.REJECTED, reason, None, n.symbol, key=key)


def check_orders(
    status: SystemStatus,
    plan: Plan,
    holdings: Mapping[str, Mapping[str, Decimal]],
    prices: Mapping[str, Decimal],
    fx: Mapping[str, Decimal],
    instruments: Mapping[str, tuple[str, str]],
    capital_sek: Decimal,
    run_key: str,
    sent_keys: Collection[str],
    cost_config: CostConfig,
    config: RiskConfig,
) -> OrderCheck:
    """Rules 1, 2, 4, 6 (per symbol), then 9, 8, 7 per net order.

    While rule 4 is active only sells may pass; any buy halts the whole run. A SELL above
    the order cap is approved with a clipped quantity (see `OrderCheck`).

    `holdings` are pre-trade (trader -> symbol -> qty); `prices`/`fx` are the
    decision-day close and SEK per unit; `instruments` maps symbol -> (mic, currency).
    capital_sek and run_key are always validated; market inputs (prices, fx,
    instruments, cost rules) only after the halt check, so missing market data never
    masks a halt.
    """
    if _finite("capital_sek", capital_sek) <= 0:
        raise ValueError("capital_sek must be > 0")
    if not isinstance(run_key, str) or not run_key:
        raise ValueError("run_key must be a non-empty str")
    halts = _halt_decisions(status)
    trip = _system_drawdown(status, config)
    buys = _liquidation_buys(plan) if trip and not halts else []
    if halts or buys:
        return OrderCheck(True, (), (), (), frozenset(), (*halts, *trip, *buys))
    _validate_inputs(plan, prices, fx, instruments, cost_config)

    blocked, found_blocked = _blocked(plan, holdings)
    decisions = [*trip, *found_blocked]
    approved: list[ApprovedOrder] = []
    dropped: list[NetOrder] = []
    already_sent: list[ApprovedOrder] = []
    for n in plan.net_orders:
        sym = n.symbol
        key = f"{run_key}:{sym}:{n.side.value}"
        # Rule 9 first, even for blocked symbols: an order already on the market must be
        # reconciled, never treated as unsent.
        dup = _idempotency(n, key, sent_keys)
        if dup is not None:
            decisions.append(dup)
            already_sent.append(ApprovedOrder(n, key))
        if dup is not None or sym in blocked:
            continue
        close, rate = prices[sym], fx[sym]
        allowed, found = _order_size(n, close, rate, capital_sek, config)
        decisions.extend(found)
        if allowed:
            order = replace(n, quantity=allowed)
            notional = _notional_sek(order, close, rate)
            costly = _cost_filter(
                order, close, rate, notional, instruments[sym], cost_config, config
            )
            decisions.extend(costly)
            if not costly:
                approved.append(ApprovedOrder(order, key))
                continue
        dropped.append(n)
    return OrderCheck(
        False,
        tuple(approved),
        tuple(dropped),
        tuple(already_sent),
        frozenset(blocked),
        tuple(decisions),
    )
