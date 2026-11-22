"""ledger tables: accounts, events, journal_entries, journal_lines

Revision ID: 0003
Revises: 0002

Database-level guards (see src/tradingbot/ledger/tables.py for the conventions):
* constraint triggers (deferred to commit) require every entry to have >= 2 lines, a total of
  zero in SEK, a sum of zero in the original amount and a single fx rate for every non-SEK
  currency (SEK is the
  numeraire, so SEK-currency lines are covered by the total; this lets rounding residue sit on
  a SEK `rounding` line);
* BEFORE INSERT triggers check line currency/scenario/closed/quantity against the account and
  entry (and reject lines for entries from an earlier transaction), the scenario of the event
  or reversed entry against the entry, and a position account's currency against its
  instrument;
* events, journal_entries and journal_lines reject UPDATE, DELETE and TRUNCATE; accounts
  reject DELETE and TRUNCATE and allow UPDATE of `closed` only.

Requires PostgreSQL 15+ (UNIQUE ... NULLS NOT DISTINCT); we run 18. The account kinds and event
types are closed lists frozen here; adding one needs a new migration.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCENARIO = "scenario ~ '^(live|paper|backtest:.+)$'"
KINDS = [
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
]
EVENT_TYPES = [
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
]


def _in(column: str, values: list[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


FUNCTIONS = """
CREATE FUNCTION ledger_block_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger table % is append-only (% not allowed)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation';
END $$;

CREATE FUNCTION ledger_accounts_update_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.scenario, NEW.trader_id, NEW.kind, NEW.currency, NEW.instrument_id)
       IS DISTINCT FROM
       (OLD.id, OLD.scenario, OLD.trader_id, OLD.kind, OLD.currency, OLD.instrument_id) THEN
        RAISE EXCEPTION 'only accounts.closed may be updated'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION ledger_account_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE inst_ccy text;
BEGIN
    IF NEW.instrument_id IS NOT NULL THEN
        SELECT currency INTO inst_ccy FROM instruments WHERE id = NEW.instrument_id;
        IF inst_ccy IS NOT NULL AND inst_ccy <> NEW.currency THEN
            RAISE EXCEPTION 'account currency % differs from instrument % currency %',
                NEW.currency, NEW.instrument_id, inst_ccy USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION ledger_entry_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE other text;
BEGIN
    IF NEW.event_id IS NOT NULL THEN
        SELECT scenario INTO other FROM events WHERE id = NEW.event_id;
        IF other IS NOT NULL AND other <> NEW.scenario THEN
            RAISE EXCEPTION 'entry and event % scenarios differ (% vs %)',
                NEW.event_id, NEW.scenario, other USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.reverses_entry_id IS NOT NULL THEN
        SELECT scenario INTO other FROM journal_entries WHERE id = NEW.reverses_entry_id;
        IF other IS NOT NULL AND other <> NEW.scenario THEN
            RAISE EXCEPTION 'reversal and reversed entry % scenarios differ (% vs %)',
                NEW.reverses_entry_id, NEW.scenario, other USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION ledger_line_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE acc accounts%ROWTYPE; entry_scenario text; entry_is_new boolean;
BEGIN
    -- FOR SHARE keeps a concurrent transaction from closing the account under us.
    SELECT * INTO acc FROM accounts WHERE id = NEW.account_id FOR SHARE;
    IF NOT FOUND THEN
        RETURN NEW;  -- the foreign key reports the missing account
    END IF;
    -- The entry must have been inserted by this very transaction (its xmin is our top-level
    -- xid), so lines cannot be added to a committed entry, not even a balanced +X/-X pair.
    -- Limit: an entry created inside a savepoint carries the subtransaction xid and is
    -- rejected; create entries and lines in the top-level transaction.
    SELECT scenario, (xmin = pg_current_xact_id()::xid) INTO entry_scenario, entry_is_new
        FROM journal_entries WHERE id = NEW.entry_id;
    IF FOUND AND NOT entry_is_new THEN
        RAISE EXCEPTION 'entry % was not created in the current transaction', NEW.entry_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF acc.currency <> NEW.currency THEN
        RAISE EXCEPTION 'line currency % differs from account % currency % (entry %)',
            NEW.currency, NEW.account_id, acc.currency, NEW.entry_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF entry_scenario IS NOT NULL AND acc.scenario <> entry_scenario THEN
        RAISE EXCEPTION 'account % scenario % differs from entry % scenario %',
            NEW.account_id, acc.scenario, NEW.entry_id, entry_scenario
            USING ERRCODE = 'check_violation';
    END IF;
    IF acc.closed THEN
        RAISE EXCEPTION 'account % is closed (entry %)', NEW.account_id, NEW.entry_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF (acc.kind = 'position') <> (NEW.quantity IS NOT NULL) THEN
        RAISE EXCEPTION 'quantity belongs on position lines only (account %, entry %)',
            NEW.account_id, NEW.entry_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.amount = 0 AND acc.kind <> 'position' THEN
        RAISE EXCEPTION 'zero amount is only allowed on position lines (account %, entry %)',
            NEW.account_id, NEW.entry_id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION ledger_entry_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    eid bigint; n int; sum_sek numeric; bad_currency text; bad_sum numeric;
BEGIN
    IF TG_TABLE_NAME = 'journal_entries' THEN eid := NEW.id; ELSE eid := NEW.entry_id; END IF;
    SELECT count(*), coalesce(sum(amount_sek), 0) INTO n, sum_sek
      FROM journal_lines WHERE entry_id = eid;
    IF n < 2 THEN
        RAISE EXCEPTION 'journal entry % needs at least two lines (has %)', eid, n
            USING ERRCODE = 'check_violation';
    END IF;
    IF sum_sek <> 0 THEN
        RAISE EXCEPTION 'journal entry % does not balance in SEK (sum %)', eid, sum_sek
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT currency, sum(amount) INTO bad_currency, bad_sum
      FROM journal_lines WHERE entry_id = eid AND currency <> 'SEK'
      GROUP BY currency HAVING sum(amount) <> 0 LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'journal entry % does not balance in % (sum %)', eid, bad_currency, bad_sum
            USING ERRCODE = 'check_violation';
    END IF;
    -- One FX rate per currency per entry: otherwise +100 EUR at 11 and -100 EUR at 10 would
    -- balance in EUR and a SEK line could hide the difference. This bounds the SEK residue to
    -- per-line rounding, which a `rounding` line absorbs.
    SELECT currency INTO bad_currency
      FROM journal_lines WHERE entry_id = eid AND currency <> 'SEK'
      GROUP BY currency HAVING count(DISTINCT fx_rate_sek) > 1 LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'journal entry % mixes fx rates for % (one rate per currency)',
            eid, bad_currency USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;
"""

TRIGGERS = """
CREATE TRIGGER events_immutable BEFORE UPDATE OR DELETE ON events
    FOR EACH ROW EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER journal_entries_immutable BEFORE UPDATE OR DELETE ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER journal_lines_immutable BEFORE UPDATE OR DELETE ON journal_lines
    FOR EACH ROW EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER accounts_no_delete BEFORE DELETE ON accounts
    FOR EACH ROW EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER accounts_update_guard BEFORE UPDATE ON accounts
    FOR EACH ROW EXECUTE FUNCTION ledger_accounts_update_guard();
CREATE TRIGGER events_no_truncate BEFORE TRUNCATE ON events
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER journal_entries_no_truncate BEFORE TRUNCATE ON journal_entries
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER journal_lines_no_truncate BEFORE TRUNCATE ON journal_lines
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER accounts_no_truncate BEFORE TRUNCATE ON accounts
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_block_mutation();
CREATE TRIGGER accounts_insert_guard BEFORE INSERT ON accounts
    FOR EACH ROW EXECUTE FUNCTION ledger_account_insert_guard();
CREATE TRIGGER journal_entries_insert_guard BEFORE INSERT ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_entry_insert_guard();
CREATE TRIGGER journal_lines_insert_guard BEFORE INSERT ON journal_lines
    FOR EACH ROW EXECUTE FUNCTION ledger_line_insert_guard();
CREATE CONSTRAINT TRIGGER journal_entries_balanced AFTER INSERT ON journal_entries
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger_entry_balanced();
CREATE CONSTRAINT TRIGGER journal_lines_balanced AFTER INSERT ON journal_lines
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger_entry_balanced();
"""

FUNCTION_NAMES = (
    "ledger_block_mutation",
    "ledger_accounts_update_guard",
    "ledger_account_insert_guard",
    "ledger_entry_insert_guard",
    "ledger_line_insert_guard",
    "ledger_entry_balanced",
)


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("trader_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=True),
        sa.Column("closed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint(_in("kind", KINDS), name=op.f("ck_accounts_kind_valid")),
        sa.CheckConstraint(SCENARIO, name=op.f("ck_accounts_scenario_valid")),
        sa.CheckConstraint(
            "(kind = 'position') = (instrument_id IS NOT NULL)",
            name=op.f("ck_accounts_position_instrument"),
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_accounts_currency_valid")),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_accounts_instrument_id_instruments"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        sa.UniqueConstraint(
            "scenario",
            "trader_id",
            "kind",
            "currency",
            "instrument_id",
            name="uq_accounts_identity",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("broker_account", sa.String(32), server_default="", nullable=False),
        sa.Column("broker_id", sa.String(64), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(_in("event_type", EVENT_TYPES), name=op.f("ck_events_event_type_valid")),
        sa.CheckConstraint(SCENARIO, name=op.f("ck_events_scenario_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_events")),
    )
    op.create_index(
        "uq_events_broker_id",
        "events",
        ["scenario", "source", "broker_account", "broker_id"],
        unique=True,
        postgresql_where=sa.text("broker_id IS NOT NULL"),
    )
    op.create_table(
        "journal_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=True),
        sa.Column("reverses_entry_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(SCENARIO, name=op.f("ck_journal_entries_scenario_valid")),
        sa.CheckConstraint(
            "reverses_entry_id <> id", name=op.f("ck_journal_entries_not_self_reversal")
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name=op.f("fk_journal_entries_event_id_events")
        ),
        sa.ForeignKeyConstraint(
            ["reverses_entry_id"],
            ["journal_entries.id"],
            name=op.f("fk_journal_entries_reverses_entry_id_journal_entries"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journal_entries")),
        sa.UniqueConstraint("reverses_entry_id", name="uq_journal_entries_reverses_entry_id"),
    )
    op.create_index("ix_journal_entries_event_id", "journal_entries", ["event_id"])
    op.create_table(
        "journal_lines",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("entry_id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("amount_sek", sa.Numeric(20, 2), nullable=False),
        sa.Column("fx_rate_sek", sa.Numeric(20, 10), nullable=False),
        sa.Column("quantity", sa.Numeric(20, 8), nullable=True),
        sa.CheckConstraint(
            "amount <> 0 OR (quantity IS NOT NULL AND quantity <> 0)",
            name=op.f("ck_journal_lines_amount_or_quantity"),
        ),
        sa.CheckConstraint(
            "quantity IS NULL OR quantity <> 0", name=op.f("ck_journal_lines_quantity_non_zero")
        ),
        sa.CheckConstraint(
            "quantity IS NULL OR amount = 0 OR sign(quantity) = sign(amount)",
            name=op.f("ck_journal_lines_quantity_sign"),
        ),
        sa.CheckConstraint("fx_rate_sek > 0", name=op.f("ck_journal_lines_fx_rate_positive")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_journal_lines_currency_valid")),
        sa.CheckConstraint(
            "currency <> 'SEK' OR (fx_rate_sek = 1 AND amount_sek = amount)",
            name=op.f("ck_journal_lines_sek_identity"),
        ),
        sa.CheckConstraint(
            "abs(amount_sek - amount * fx_rate_sek) <= 0.005",
            name=op.f("ck_journal_lines_sek_consistent"),
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"],
            ["journal_entries.id"],
            name=op.f("fk_journal_lines_entry_id_journal_entries"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["accounts.id"], name=op.f("fk_journal_lines_account_id_accounts")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journal_lines")),
    )
    op.create_index("ix_journal_lines_entry_id", "journal_lines", ["entry_id"])
    op.create_index("ix_journal_lines_account_id", "journal_lines", ["account_id"])
    op.execute(FUNCTIONS)
    op.execute(TRIGGERS)


def downgrade() -> None:
    # Dropping a table drops its triggers; the functions are dropped afterwards.
    op.drop_table("journal_lines")
    op.drop_table("journal_entries")
    op.drop_table("events")
    op.drop_table("accounts")
    for name in FUNCTION_NAMES:
        op.execute(f"DROP FUNCTION {name}()")
