"""risk_runs and risk_log tables

Revision ID: 0004
Revises: 0003

risk_runs is the header per (scenario, run_key, stage); risk_log has one immutable row per
risk decision (docs/design/risk.md). Reuses the trigger function
ledger_block_mutation() from 0003 to reject UPDATE, DELETE and TRUNCATE.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STAGES = ["targets", "orders"]
ACTIONS = ["HALTED", "DISABLED", "TRIMMED", "REJECTED", "DROPPED", "ALERT"]


def _in(column: str, values: list[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "risk_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("decision_date", sa.Date(), nullable=False),
        sa.Column("decision_count", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "scenario ~ '^(live|paper|backtest:.+)$'", name=op.f("ck_risk_runs_scenario_valid")
        ),
        sa.CheckConstraint("btrim(run_key) <> ''", name=op.f("ck_risk_runs_run_key_not_empty")),
        sa.CheckConstraint(_in("stage", STAGES), name=op.f("ck_risk_runs_stage_valid")),
        sa.CheckConstraint(
            "decision_count >= 0", name=op.f("ck_risk_runs_decision_count_non_negative")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_runs")),
        sa.UniqueConstraint("scenario", "run_key", "stage", name="uq_risk_runs_run_stage"),
    )
    op.create_table(
        "risk_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("risk_run_id", sa.BigInteger(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("rule", sa.SmallInteger(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("trader_id", sa.String(64), nullable=True),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("seq >= 0", name=op.f("ck_risk_log_seq_non_negative")),
        sa.CheckConstraint("rule BETWEEN 1 AND 9", name=op.f("ck_risk_log_rule_valid")),
        sa.CheckConstraint(_in("action", ACTIONS), name=op.f("ck_risk_log_action_valid")),
        sa.CheckConstraint("btrim(trader_id) <> ''", name=op.f("ck_risk_log_trader_id_not_empty")),
        sa.CheckConstraint("btrim(symbol) <> ''", name=op.f("ck_risk_log_symbol_not_empty")),
        sa.CheckConstraint("btrim(reason) <> ''", name=op.f("ck_risk_log_reason_not_empty")),
        sa.CheckConstraint(
            "jsonb_typeof(details) = 'object'", name=op.f("ck_risk_log_details_is_object")
        ),
        sa.ForeignKeyConstraint(
            ["risk_run_id"], ["risk_runs.id"], name=op.f("fk_risk_log_risk_run_id_risk_runs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_log")),
        sa.UniqueConstraint("risk_run_id", "seq", name="uq_risk_log_run_seq"),
    )
    for table in ("risk_runs", "risk_log"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION ledger_block_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION ledger_block_mutation()"
        )


def downgrade() -> None:
    op.drop_table("risk_log")  # drops its triggers too
    op.drop_table("risk_runs")
