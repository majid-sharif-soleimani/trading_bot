from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from tradingbot.db import Base
from tradingbot.ledger import tables as _tables  # noqa: F401

D = Decimal


def test_metadata_has_ledger_tables() -> None:
    assert {"accounts", "events", "journal_entries", "journal_lines"} <= set(Base.metadata.tables)


@pytest.fixture
def ledger(
    db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Engine]:
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    try:
        yield db_engine
    finally:
        command.downgrade(cfg, "base")


def _scalar(conn: Connection, sql: str, **p: Any) -> Any:
    return conn.execute(text(sql), p).scalar_one()


def _account(
    conn: Connection,
    kind: str,
    ccy: str = "SEK",
    scenario: str = "live",
    trader: str = "t1",
    instrument: int | None = None,
) -> int:
    return int(
        _scalar(
            conn,
            "INSERT INTO accounts (scenario, trader_id, kind, currency, instrument_id) "
            "VALUES (:s, :t, :k, :c, :i) RETURNING id",
            s=scenario,
            t=trader,
            k=kind,
            c=ccy,
            i=instrument,
        )
    )


def _event(conn: Connection, scenario: str = "live") -> int:
    return int(
        _scalar(
            conn,
            "INSERT INTO events (scenario, event_type, event_date, source, payload) "
            "VALUES (:s, 'deposit', '2024-01-02', 'ibkr', '{}') RETURNING id",
            s=scenario,
        )
    )


def _entry(
    conn: Connection, scenario: str = "live", reverses: int | None = None, event: int | None = None
) -> int:
    return int(
        _scalar(
            conn,
            "INSERT INTO journal_entries (scenario, entry_date, description, reverses_entry_id,"
            " event_id) VALUES (:s, '2024-01-02', 'x', :r, :e) RETURNING id",
            s=scenario,
            r=reverses,
            e=event,
        )
    )


def _add_line(
    conn: Connection,
    entry: int,
    account: int,
    amount: str,
    ccy: str = "SEK",
    sek: str | None = None,
    fx: str = "1",
    qty: str | None = None,
) -> None:
    conn.execute(
        text(
            "INSERT INTO journal_lines (entry_id, account_id, amount, currency, amount_sek,"
            " fx_rate_sek, quantity) VALUES (:e, :a, :m, :c, :sek, :fx, :q)"
        ),
        {
            "e": entry,
            "a": account,
            "m": D(amount),
            "c": ccy,
            "sek": D(sek if sek is not None else amount),
            "fx": D(fx),
            "q": None if qty is None else D(qty),
        },
    )


def _balanced(conn: Connection, scenario: str = "live", amount: str = "100") -> int:
    cash = _account(conn, "cash", scenario=scenario, trader=f"c{scenario}")
    cap = _account(conn, "allocated_capital", scenario=scenario, trader=f"c{scenario}")
    e = _entry(conn, scenario)
    _add_line(conn, e, cash, amount)
    _add_line(conn, e, cap, f"-{amount}")
    return e


def _fails(engine: Engine, fn: Callable[[Connection], object], match: str) -> None:
    """Run fn in one transaction; it must fail with an integrity error containing `match`."""
    with pytest.raises(IntegrityError, match=match), engine.begin() as conn:
        fn(conn)


def _sql(sql: str) -> Callable[[Connection], object]:
    return lambda conn: conn.execute(text(sql))


@pytest.mark.db
def test_migration_roundtrip_and_metadata_clean(
    db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    try:
        with db_engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    finally:
        command.downgrade(cfg, "base")
    with db_engine.connect() as conn:
        tables = set(conn.execute(text("SELECT tablename FROM pg_tables")).scalars())
        funcs = set(
            conn.execute(
                text("SELECT proname FROM pg_proc WHERE proname LIKE 'ledger\\_%'")
            ).scalars()
        )
    assert not {"accounts", "events", "journal_entries", "journal_lines"} & tables
    assert funcs == set()
    command.upgrade(cfg, "head")  # upgrade again after a clean downgrade
    command.downgrade(cfg, "base")


@pytest.mark.db
def test_balanced_entry_and_fx_conversion_via_fx_exchange_commit(ledger: Engine) -> None:
    with ledger.begin() as conn:
        _balanced(conn)
        cash_eur = _account(conn, "cash", "EUR")
        ex_eur = _account(conn, "fx_exchange", "EUR")
        ex_sek = _account(conn, "fx_exchange", "SEK")
        cash_sek = _account(conn, "cash", "SEK", trader="t2")
        e = _entry(conn)
        _add_line(conn, e, cash_eur, "-100.00", "EUR", "-1100.00", "11")
        _add_line(conn, e, ex_eur, "100.00", "EUR", "1100.00", "11")
        _add_line(conn, e, ex_sek, "-1100.00")
        _add_line(conn, e, cash_sek, "1100.00")
    with ledger.connect() as conn:
        assert _scalar(conn, "SELECT count(*) FROM journal_lines") == 6


@pytest.mark.db
def test_unbalanced_and_short_entries_rejected_at_commit(ledger: Engine) -> None:
    def unbalanced(conn: Connection) -> None:
        a = _account(conn, "cash")
        b = _account(conn, "allocated_capital")
        e = _entry(conn)
        _add_line(conn, e, a, "100")
        _add_line(conn, e, b, "-99")

    def single(conn: Connection) -> None:
        e = _entry(conn)
        _add_line(conn, e, _account(conn, "cash"), "100")

    def empty(conn: Connection) -> None:
        _entry(conn)

    def one_currency_off(conn: Connection) -> None:
        # SEK sums to zero but the EUR amounts do not.
        a = _account(conn, "cash", "EUR")
        b = _account(conn, "allocated_capital", "EUR")
        e = _entry(conn)
        _add_line(conn, e, a, "10", "EUR", "100", "10")
        _add_line(conn, e, b, "-9", "EUR", "-100", "11.1111111111")

    def eur_fill_with_sek_fee(conn: Connection) -> None:
        # EUR lines are off by 1 while the SEK total is zero thanks to a SEK line.
        a = _account(conn, "cash", "EUR")
        b = _account(conn, "fx_exchange", "EUR")
        fee = _account(conn, "commissions")
        e = _entry(conn)
        _add_line(conn, e, a, "10.00", "EUR", "110.00", "11")
        _add_line(conn, e, b, "-9.00", "EUR", "-99.00", "11")
        _add_line(conn, e, fee, "-11.00")

    def mixed_rates(conn: Connection) -> None:
        a = _account(conn, "cash", "EUR")
        b = _account(conn, "fx_exchange", "EUR")
        r = _account(conn, "rounding")
        e = _entry(conn)
        _add_line(conn, e, a, "100.00", "EUR", "1100.00", "11")
        _add_line(conn, e, b, "-100.00", "EUR", "-1000.00", "10")
        _add_line(conn, e, r, "-100.00")

    _fails(ledger, mixed_rates, "mixes fx rates for EUR")
    _fails(ledger, unbalanced, "does not balance in SEK")
    _fails(ledger, single, "at least two lines")
    _fails(ledger, empty, "at least two lines")
    _fails(ledger, one_currency_off, "does not balance in EUR")
    _fails(ledger, eur_fill_with_sek_fee, "does not balance in EUR")
    with ledger.connect() as conn:
        assert _scalar(conn, "SELECT count(*) FROM journal_entries") == 0


@pytest.mark.db
def test_lines_cannot_be_added_to_a_committed_entry(ledger: Engine) -> None:
    with ledger.begin() as conn:
        e = _balanced(conn)
        accs = conn.execute(text("SELECT id FROM accounts ORDER BY id")).scalars().all()

    def unbalanced(conn: Connection) -> None:
        _add_line(conn, e, accs[0], "5")

    def balanced_pair(conn: Connection) -> None:
        _add_line(conn, e, accs[0], "5")
        _add_line(conn, e, accs[1], "-5")

    _fails(ledger, unbalanced, "not created in the current transaction")
    _fails(ledger, balanced_pair, "not created in the current transaction")


@pytest.mark.db
def test_immutable_tables(ledger: Engine) -> None:
    with ledger.begin() as conn:
        _event(conn)
        _balanced(conn)
    for sql in (
        "UPDATE events SET source = 'x'",
        "DELETE FROM events",
        "TRUNCATE events CASCADE",
        "UPDATE journal_entries SET description = 'y'",
        "DELETE FROM journal_entries",
        "TRUNCATE journal_entries CASCADE",
        "UPDATE journal_lines SET currency = 'SEK'",
        "DELETE FROM journal_lines",
        "TRUNCATE journal_lines",
        "DELETE FROM accounts",
        "TRUNCATE accounts CASCADE",
    ):
        _fails(ledger, _sql(sql), "append-only")
    for sql in (
        "UPDATE accounts SET trader_id = 'z'",
        "UPDATE accounts SET kind = 'cash'",
        "UPDATE accounts SET scenario = 'paper'",
    ):
        _fails(ledger, _sql(sql), "only accounts.closed")
    with ledger.begin() as conn:  # closed is the one mutable account column
        conn.execute(
            text("UPDATE accounts SET closed = true WHERE id = (SELECT min(id) FROM accounts)")
        )
        assert _scalar(conn, "SELECT count(*) FROM accounts WHERE closed") == 1


@pytest.mark.db
def test_closed_account_takes_no_lines(ledger: Engine) -> None:
    with ledger.begin() as conn:
        a = _account(conn, "cash")
        conn.execute(text("UPDATE accounts SET closed = true"))

    def post(conn: Connection) -> None:
        e = _entry(conn)
        _add_line(conn, e, a, "1")
        _add_line(conn, e, _account(conn, "allocated_capital"), "-1")

    _fails(ledger, post, "is closed")


@pytest.mark.db
def test_reversal_once_only(ledger: Engine) -> None:
    with ledger.begin() as conn:
        e = _balanced(conn)
        accs = conn.execute(text("SELECT id FROM accounts ORDER BY id")).scalars().all()
        r = _entry(conn, reverses=e)
        _add_line(conn, r, accs[0], "-100")
        _add_line(conn, r, accs[1], "100")

    def second(conn: Connection) -> None:
        r2 = _entry(conn, reverses=e)
        _add_line(conn, r2, accs[0], "-100")
        _add_line(conn, r2, accs[1], "100")

    _fails(ledger, second, "uq_journal_entries_reverses_entry_id")
    _fails(
        ledger,
        lambda conn: conn.execute(
            text(
                "INSERT INTO journal_entries"
                " (id, scenario, entry_date, description, reverses_entry_id)"
                " VALUES (999999, 'live', '2024-01-02', 'x', 999999)"
            )
        ),
        "not_self_reversal",
    )


@pytest.mark.db
def test_currency_and_scenario_consistency(ledger: Engine) -> None:
    def wrong_currency(conn: Connection) -> None:
        a = _account(conn, "cash", "EUR")
        b = _account(conn, "allocated_capital")
        e = _entry(conn)
        _add_line(conn, e, a, "10")  # SEK line on an EUR account
        _add_line(conn, e, b, "-10")

    def mixed_scenario(conn: Connection) -> None:
        a = _account(conn, "cash", scenario="backtest:r1")
        b = _account(conn, "allocated_capital")
        e = _entry(conn)
        _add_line(conn, e, a, "10")
        _add_line(conn, e, b, "-10")

    def event_scenario(conn: Connection) -> None:
        _entry(conn, event=_event(conn, "paper"))

    def reversal_scenario(conn: Connection) -> None:
        e = _balanced(conn, "paper")
        _entry(conn, "live", reverses=e)

    _fails(ledger, wrong_currency, "differs from account")
    _fails(ledger, mixed_scenario, "scenario backtest:r1 differs from entry")
    _fails(ledger, event_scenario, "entry and event .* scenarios differ")
    _fails(ledger, reversal_scenario, "reversed entry .* scenarios differ")
    with ledger.begin() as conn:  # a separate scenario on its own works
        _balanced(conn, "backtest:r1")


@pytest.mark.db
def test_line_field_checks(ledger: Engine) -> None:
    with ledger.begin() as conn:
        a = _account(conn, "cash", "EUR")
        b = _account(conn, "fx_exchange", "EUR")
        sek_a = _account(conn, "cash", trader="t9")

    def bad_line(account: int, amount: str, ccy: str, sek: str, fx: str) -> Any:
        def run(conn: Connection) -> None:
            _add_line(conn, _entry(conn), account, amount, ccy, sek, fx)

        return run

    _fails(ledger, bad_line(a, "0", "EUR", "0", "10"), "zero amount")
    _fails(ledger, bad_line(a, "10", "EUR", "0", "0"), "ck_journal_lines_fx_rate_positive")
    _fails(ledger, bad_line(a, "10", "EUR", "101", "10"), "ck_journal_lines_sek_consistent")
    _fails(ledger, bad_line(sek_a, "10", "SEK", "20", "2"), "ck_journal_lines_sek_identity")
    with ledger.begin() as conn:
        e = _entry(conn)
        _add_line(conn, e, a, "10.00", "EUR", "112.00", "11.2")
        _add_line(conn, e, b, "-10.00", "EUR", "-112.00", "11.2")


@pytest.mark.db
def test_position_account_rules(ledger: Engine) -> None:
    with ledger.begin() as conn:
        inst = int(
            _scalar(
                conn,
                "INSERT INTO instruments (symbol, isin, exchange, currency) "
                "VALUES ('VOLV-B', 'SE0000115446', 'XSTO', 'SEK') RETURNING id",
            )
        )
    _fails(ledger, lambda conn: _account(conn, "position"), "ck_accounts_position_instrument")
    _fails(
        ledger,
        lambda conn: _account(conn, "cash", instrument=inst),
        "ck_accounts_position_instrument",
    )
    _fails(
        ledger,
        lambda conn: _account(conn, "position", "EUR", instrument=inst),
        "differs from instrument",
    )
    _fails(
        ledger,
        lambda conn: (_account(conn, "cash"), _account(conn, "cash")),
        "uq_accounts_identity",
    )
    with ledger.begin() as conn:
        pos = _account(conn, "position", instrument=inst)
        cash = _account(conn, "cash")
        e = _entry(conn)
        _add_line(conn, e, pos, "1000.00", qty="10.5")
        _add_line(conn, e, cash, "-1000.00")
        # split: quantity changes at zero cost (zero amount allowed on position lines only)
        s = _entry(conn)
        _add_line(conn, s, pos, "0", qty="10.5")
        _add_line(conn, s, cash, "1")
        _add_line(conn, s, _account(conn, "allocated_capital"), "-1")

    def no_qty(conn: Connection) -> None:
        e = _entry(conn)
        _add_line(conn, e, pos, "5")
        _add_line(conn, e, cash, "-5")

    def qty_on_cash(conn: Connection) -> None:
        e = _entry(conn)
        _add_line(conn, e, pos, "5", qty="1")
        _add_line(conn, e, cash, "-5", qty="1")

    def sign_mismatch(conn: Connection) -> None:
        e = _entry(conn)
        _add_line(conn, e, pos, "5", qty="-1")
        _add_line(conn, e, cash, "-5")

    def zero_both(conn: Connection) -> None:
        _add_line(conn, _entry(conn), pos, "0", qty="0")

    def zero_qty(conn: Connection) -> None:
        _add_line(conn, _entry(conn), pos, "5", qty="0")

    _fails(ledger, no_qty, "quantity belongs on position")
    _fails(ledger, qty_on_cash, "quantity belongs on position")
    _fails(ledger, sign_mismatch, "ck_journal_lines_quantity_sign")
    _fails(ledger, zero_both, "ck_journal_lines_amount_or_quantity")
    _fails(ledger, zero_qty, "ck_journal_lines_quantity_non_zero")


@pytest.mark.db
def test_event_broker_id_unique_when_present(ledger: Engine) -> None:
    sql = (
        "INSERT INTO events (scenario, event_type, event_date, source, broker_id, payload) "
        "VALUES ('live', 'fill', '2024-01-02', 'ibkr', :b, '{\"a\": 1}')"
    )
    with ledger.begin() as conn:
        conn.execute(text(sql), {"b": None})
        conn.execute(text(sql), {"b": None})  # no broker id: may repeat
        conn.execute(text(sql), {"b": "X1"})
    _fails(ledger, lambda conn: conn.execute(text(sql), {"b": "X1"}), "uq_events_broker_id")
    _fails(
        ledger,
        lambda conn: conn.execute(text(sql.replace("'fill'", "'bogus'")), {"b": "X2"}),
        "ck_events_event_type_valid",
    )
