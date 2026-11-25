"""Inputs and results of the multi-trader engine (docs/design/multi-trader.md)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from tradingbot.backtest.engine import (
    CashEvent,
    Decision,
    EquityPoint,
    Fill,
    OrderNote,
    Schedule,
)
from tradingbot.coordinator import TraderPart
from tradingbot.risk import RiskDecision
from tradingbot.strategies.base import Strategy
from tradingbot.traders.config import UNALLOCATED

FillKind = Literal["internal", "market"]
RiskStage = Literal["targets", "orders"]


@dataclass(frozen=True)
class EngineTrader:
    """One enabled trader; `share` of total capital at the start, then dated `changes`."""

    trader_id: str
    strategy: Strategy
    symbols: tuple[str, ...]
    schedule: Schedule
    share: Decimal
    changes: tuple[tuple[date, Decimal], ...] = ()  # strictly ascending days

    def __post_init__(self) -> None:
        if not self.trader_id or self.trader_id == UNALLOCATED:
            raise ValueError(f"invalid trader id {self.trader_id!r}")
        if not self.symbols or len(set(self.symbols)) != len(self.symbols):
            raise ValueError(f"{self.trader_id}: symbols must be non-empty and unique")
        for share in (self.share, *(s for _, s in self.changes)):
            if not isinstance(share, Decimal) or not share.is_finite() or not 0 <= share <= 1:
                raise ValueError(f"{self.trader_id}: share must be a Decimal within [0, 1]")
        if any(a >= b for (a, _), (b, _) in pairwise(self.changes)):
            raise ValueError(f"{self.trader_id}: share changes must be strictly ascending")

    def share_on(self, day: date) -> Decimal:
        return next((s for d, s in reversed(self.changes) if d <= day), self.share)


def check_shares(run_id: str, traders: Sequence[EngineTrader]) -> None:
    """Raise if the shares sum to more than 1 at the start or on a change date."""
    days = sorted({d for t in traders for d, _ in t.changes})
    for day in (date.min, *days):
        shares = {t.trader_id: t.share_on(day) for t in traders}
        if (total := sum(shares.values(), Decimal(0))) > 1:
            when = "at the start" if day == date.min else f"on {day}"
            parts = ", ".join(f"{t} {s}" for t, s in sorted(shares.items()) if s)
            raise ValueError(f"{run_id}: shares sum to more than 1 {when}: {total} ({parts})")


@dataclass(frozen=True)
class TraderFillPart:
    """One trader's part of a market fill or internal cross, ready for posting."""

    session: date
    symbol: str
    kind: FillKind
    part: TraderPart
    price: Decimal  # unrounded fill price, or the open for an internal part
    currency: str
    fx_rate_sek: Decimal  # the fill day's quote

    def broker_id(self, run_id: str) -> str:
        return f"{run_id}:{self.session}:{self.symbol}:{self.part.trader_id}:{self.kind}"


@dataclass(frozen=True)
class TraderCashEvent:
    """A trader's part of a dividend, or the split of its lot (`ratio` = new, old shares)."""

    trader_id: str
    event: CashEvent
    fx_rate_sek: Decimal  # the session's quote
    ratio: tuple[int, int] | None = None


@dataclass(frozen=True)
class Transfer:
    """SEK moved at the close from `unallocated` to the trader (negative: to `unallocated`)."""

    session: date
    trader_id: str
    amount: Decimal


@dataclass(frozen=True)
class TraderNote:
    """`note.quantity` was requested, `filled` is what remained of it."""

    trader_id: str
    note: OrderNote
    filled: Decimal = Decimal(0)


@dataclass(frozen=True)
class TraderDecision:
    """The strategy's own target, before the risk rules."""

    trader_id: str
    decision: Decision


@dataclass(frozen=True)
class RiskRun:
    """One risk stage of one close; becomes a `risk_runs` header with its decisions."""

    run_key: str
    stage: RiskStage
    decision_date: date
    decisions: tuple[RiskDecision, ...]


@dataclass(frozen=True)
class FundedBuys:
    """SEK value at the fill opens of a trader's buys before and after funding.

    Symbols without a bar, blocked and risk-dropped symbols are not counted, nor is a buy that
    a split scales to zero shares. A market part dropped after a split (bar present) counts
    as requested but unfunded.
    """

    requested: Decimal = Decimal(0)
    funded: Decimal = Decimal(0)


@dataclass(frozen=True)
class Trips:
    """First session of the rule 4 latch, and of each trader disabled by rule 3."""

    system: date | None = None
    traders: Mapping[str, date] = field(default_factory=dict)


@dataclass(frozen=True)
class MultiResult:
    run_id: str
    equity_curve: tuple[EquityPoint, ...]  # system, including `unallocated`
    trader_equity: Mapping[str, tuple[EquityPoint, ...]]
    start_unallocated_sek: Decimal  # before any transfer
    fills: tuple[Fill, ...]  # market orders
    trader_fills: tuple[TraderFillPart, ...]
    cash_events: tuple[TraderCashEvent, ...]
    order_notes: tuple[TraderNote, ...]
    decisions: tuple[TraderDecision, ...]
    risk_runs: tuple[RiskRun, ...]
    funding: Mapping[str, FundedBuys]
    trips: Trips
    data_snapshot: str
    transfers: tuple[Transfer, ...] = ()
    # Traders whose share changed: SEK they still owe `unallocated`, negative if it owes them.
    dues: Mapping[str, Decimal] = field(default_factory=dict)

    def flows(self, owner: str) -> dict[date, Decimal]:
        """Capital in (out: negative) per session, of a trader or `unallocated`."""
        out: dict[date, Decimal] = {}
        for x in self.transfers:
            if owner in (x.trader_id, UNALLOCATED):
                amount = x.amount if owner == x.trader_id else -x.amount
                out[x.session] = out.get(x.session, Decimal(0)) + amount
        return out
