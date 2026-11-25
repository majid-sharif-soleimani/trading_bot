"""ORM tables for the ledger: accounts, events, journal_entries, journal_lines, snapshots.

Conventions
-----------
* Signed amounts: debit > 0, credit < 0. Every entry sums to zero in SEK.
* Money is Numeric(20, 2) (minor unit), FX rates Numeric(20, 10), quantities Numeric(20, 8).
  Broker values with more decimals are rounded HALF_UP to the minor unit by the poster (the
  exact rule is fixed in T3.2); the database never rounds.
* A position account holds COST BASIS in the instrument currency in `amount`; the number of
  shares is carried in `journal_lines.quantity` (required on position lines, forbidden elsewhere).
* `scenario` ('live', 'paper', 'backtest:<run>') separates results in one ledger. Lines, events
  and reversals may not mix scenarios (enforced by triggers in migration 0003).
* Balance rules, FX through `fx_exchange`, HALF_UP rounding, position-line rules and the
  savepoint caveat are described in docs/design/ledger.md.
* Kinds and event types are closed lists frozen in migration 0003; adding one needs a new
  migration.

The behavioural invariants (balanced entries, immutability, currency/scenario consistency) are
enforced by Postgres triggers created in migrations/versions/0003_ledger.py, not by the ORM.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tradingbot.db import Base

AMOUNT = Numeric(20, 2)
RATE = Numeric(20, 10)
QUANTITY = Numeric(20, 8)

ACCOUNT_KINDS = (
    "cash",
    "position",
    "commissions",
    "fx_costs",
    "side_costs",
    "realized_pnl",
    "dividends",
    "withholding_tax",
    "allocated_capital",
    "fx_exchange",
    "fx_result",
    "rounding",
)
EVENT_TYPES = (
    "deposit",
    "withdrawal",
    "order",
    "fill",
    "commission",
    "fx_conversion",
    "dividend",
    "withholding_tax",
    "split",
    "side_cost",
)
SCENARIO_PATTERN = "^(live|paper|backtest:.+)$"


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class AccountRow(Base):
    """A ledger account of one trader in one scenario.

    Accounts are never deleted. The only mutable column is `closed` (a closed account takes no
    new lines); every other column is frozen by a trigger because lines refer to them.
    """

    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint(
            "scenario",
            "trader_id",
            "kind",
            "currency",
            "instrument_id",
            name="uq_accounts_identity",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(_in_list("kind", ACCOUNT_KINDS), name="kind_valid"),
        CheckConstraint(f"scenario ~ '{SCENARIO_PATTERN}'", name="scenario_valid"),
        CheckConstraint(
            "(kind = 'position') = (instrument_id IS NOT NULL)", name="position_instrument"
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scenario: Mapped[str] = mapped_column(String(64))
    trader_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(3))
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id"))
    closed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class EventRow(Base):
    """A raw, immutable event with its broker id when it has one."""

    __tablename__ = "events"
    __table_args__ = (
        Index(
            "uq_events_broker_id",
            "scenario",
            "source",
            "broker_account",
            "broker_id",
            unique=True,
            postgresql_where=text("broker_id IS NOT NULL"),
        ),
        CheckConstraint(_in_list("event_type", EVENT_TYPES), name="event_type_valid"),
        CheckConstraint(f"scenario ~ '{SCENARIO_PATTERN}'", name="scenario_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scenario: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(32))
    event_date: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(32))
    broker_account: Mapped[str] = mapped_column(String(32), server_default="")
    broker_id: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JournalEntryRow(Base):
    """A balanced accounting entry.

    `event_id` is nullable: most entries come from a raw event, but reversals, opening balances
    and capital allocations are internal decisions with no broker event. A reversal sets
    `reverses_entry_id`; an entry can be reversed at most once.
    """

    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("reverses_entry_id", name="uq_journal_entries_reverses_entry_id"),
        CheckConstraint(f"scenario ~ '{SCENARIO_PATTERN}'", name="scenario_valid"),
        CheckConstraint("reverses_entry_id <> id", name="not_self_reversal"),
        Index("ix_journal_entries_event_id", "event_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scenario: Mapped[str] = mapped_column(String(64))
    entry_date: Mapped[date] = mapped_column(Date)
    description: Mapped[str] = mapped_column(String(255))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id"))
    reverses_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JournalLineRow(Base):
    """One signed line (debit > 0, credit < 0) in the account's own currency plus its SEK value.

    Invariants: per entry the sum of `amount_sek` is zero (universal: an FX conversion has two
    currencies); when all lines of an entry share one currency the sum of `amount` is zero too.
    Each line's `amount_sek` equals `amount * fx_rate_sek` to within half a minor unit; SEK
    lines have fx 1 and amount_sek = amount. Rounding residue is the poster's job (T3.2).
    """

    __tablename__ = "journal_lines"
    __table_args__ = (
        CheckConstraint(
            "amount <> 0 OR (quantity IS NOT NULL AND quantity <> 0)", name="amount_or_quantity"
        ),
        CheckConstraint("quantity IS NULL OR quantity <> 0", name="quantity_non_zero"),
        CheckConstraint(
            "quantity IS NULL OR amount = 0 OR sign(quantity) = sign(amount)", name="quantity_sign"
        ),
        CheckConstraint("fx_rate_sek > 0", name="fx_rate_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_valid"),
        CheckConstraint(
            "currency <> 'SEK' OR (fx_rate_sek = 1 AND amount_sek = amount)", name="sek_identity"
        ),
        CheckConstraint("abs(amount_sek - amount * fx_rate_sek) <= 0.005", name="sek_consistent"),
        Index("ix_journal_lines_entry_id", "entry_id"),
        Index("ix_journal_lines_account_id", "account_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id"))
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    amount: Mapped[Decimal] = mapped_column(AMOUNT)
    currency: Mapped[str] = mapped_column(String(3))
    amount_sek: Mapped[Decimal] = mapped_column(AMOUNT)
    fx_rate_sek: Mapped[Decimal] = mapped_column(RATE)
    quantity: Mapped[Decimal | None] = mapped_column(QUANTITY)


class SnapshotRow(Base):
    """Daily value of one trader (or `unallocated`) at the close; `trader_id` NULL = the system.

    Append-only (triggers from migration 0005). Each value is rounded HALF_UP on its own, so NAV
    may differ by 0.01 from cash plus positions.
    """

    __tablename__ = "snapshots"
    __table_args__ = (
        UniqueConstraint(
            "scenario",
            "snapshot_date",
            "trader_id",
            name="uq_snapshots_identity",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(f"scenario ~ '{SCENARIO_PATTERN}'", name="scenario_valid"),
        CheckConstraint("btrim(trader_id) <> ''", name="trader_id_not_empty"),
        CheckConstraint("abs(nav_sek - cash_sek - positions_sek) <= 0.01", name="nav_is_sum"),
        CheckConstraint("net_capital_sek <> 'NaN'", name="net_capital_is_number"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scenario: Mapped[str] = mapped_column(String(64))
    snapshot_date: Mapped[date] = mapped_column(Date)
    trader_id: Mapped[str | None] = mapped_column(String(64))
    nav_sek: Mapped[Decimal] = mapped_column(AMOUNT)
    cash_sek: Mapped[Decimal] = mapped_column(AMOUNT)
    positions_sek: Mapped[Decimal] = mapped_column(AMOUNT)
    net_capital_sek: Mapped[Decimal] = mapped_column(AMOUNT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
