"""ORM tables for the risk log: `risk_runs` (one header per run and stage) and `risk_log`
(one immutable row per RiskDecision).

Rows are append-only (triggers from migration 0004 reject UPDATE, DELETE and TRUNCATE). A
header exists even for a run with zero decisions, so "never logged" differs from "logged,
nothing to report". `seq` orders the decisions within a header. Kept out of `risk/rules.py` so
the rules stay free of database imports.
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tradingbot.db import Base
from tradingbot.ledger.tables import SCENARIO_PATTERN

STAGES = ("targets", "orders")
RISK_ACTIONS = ("HALTED", "DISABLED", "TRIMMED", "REJECTED", "DROPPED", "ALERT")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class RiskRunRow(Base):
    __tablename__ = "risk_runs"
    __table_args__ = (
        UniqueConstraint("scenario", "run_key", "stage", name="uq_risk_runs_run_stage"),
        CheckConstraint(f"scenario ~ '{SCENARIO_PATTERN}'", name="scenario_valid"),
        CheckConstraint("btrim(run_key) <> ''", name="run_key_not_empty"),
        CheckConstraint(_in_list("stage", STAGES), name="stage_valid"),
        CheckConstraint("decision_count >= 0", name="decision_count_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scenario: Mapped[str] = mapped_column(String(64))
    run_key: Mapped[str] = mapped_column(Text)
    stage: Mapped[str] = mapped_column(String(16))
    decision_date: Mapped[date] = mapped_column(Date)
    decision_count: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RiskLogRow(Base):
    __tablename__ = "risk_log"
    __table_args__ = (
        UniqueConstraint("risk_run_id", "seq", name="uq_risk_log_run_seq"),
        CheckConstraint("seq >= 0", name="seq_non_negative"),
        CheckConstraint("rule BETWEEN 1 AND 9", name="rule_valid"),
        CheckConstraint(_in_list("action", RISK_ACTIONS), name="action_valid"),
        CheckConstraint("btrim(trader_id) <> ''", name="trader_id_not_empty"),
        CheckConstraint("btrim(symbol) <> ''", name="symbol_not_empty"),
        CheckConstraint("btrim(reason) <> ''", name="reason_not_empty"),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="details_is_object"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    risk_run_id: Mapped[int] = mapped_column(ForeignKey("risk_runs.id"))
    seq: Mapped[int]
    rule: Mapped[int] = mapped_column(SmallInteger)
    action: Mapped[str] = mapped_column(String(16))
    trader_id: Mapped[str | None] = mapped_column(String(64))
    symbol: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, str]] = mapped_column(JSONB)  # JSONB does not keep key order
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
