"""snapshots table

Revision ID: 0005
Revises: 0004

Daily value per scenario, session and trader (NULL trader = the whole system), see
docs/design/ledger.md. Reuses the trigger function ledger_block_mutation() from 0003 to reject
UPDATE, DELETE and TRUNCATE. Needs PostgreSQL 15 or later (NULLS NOT DISTINCT), as 0003 does.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("trader_id", sa.String(64), nullable=True),
        sa.Column("nav_sek", sa.Numeric(20, 2), nullable=False),
        sa.Column("cash_sek", sa.Numeric(20, 2), nullable=False),
        sa.Column("positions_sek", sa.Numeric(20, 2), nullable=False),
        sa.Column("net_capital_sek", sa.Numeric(20, 2), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "scenario ~ '^(live|paper|backtest:.+)$'", name=op.f("ck_snapshots_scenario_valid")
        ),
        sa.CheckConstraint("btrim(trader_id) <> ''", name=op.f("ck_snapshots_trader_id_not_empty")),
        sa.CheckConstraint(
            "abs(nav_sek - cash_sek - positions_sek) <= 0.01", name=op.f("ck_snapshots_nav_is_sum")
        ),
        sa.CheckConstraint(
            "net_capital_sek <> 'NaN'", name=op.f("ck_snapshots_net_capital_is_number")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_snapshots")),
        sa.UniqueConstraint(
            "scenario",
            "snapshot_date",
            "trader_id",
            name="uq_snapshots_identity",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.execute(
        "CREATE TRIGGER snapshots_immutable BEFORE UPDATE OR DELETE ON snapshots "
        "FOR EACH ROW EXECUTE FUNCTION ledger_block_mutation()"
    )
    op.execute(
        "CREATE TRIGGER snapshots_no_truncate BEFORE TRUNCATE ON snapshots "
        "FOR EACH STATEMENT EXECUTE FUNCTION ledger_block_mutation()"
    )


def downgrade() -> None:
    op.drop_table("snapshots")  # drops its triggers too
