"""DB tests: drafts from the posting layer pass the migration 0003 guards and read back intact."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tradingbot.ledger.posting import (
    AccountKey,
    EntryDraft,
    EventDraft,
    Leg,
    build_entry,
    post_deposit,
    post_withdrawal,
    reverse,
)
from tradingbot.ledger.posting_cash import post_dividend, post_fx_conversion
from tradingbot.ledger.tables import AccountRow, EventRow, JournalEntryRow
from tradingbot.ledger.writer import load_entry, post, post_reversal

pytestmark = pytest.mark.db

D = Decimal
DAY = date(2024, 1, 2)


def _eur_entry_with_rounding() -> tuple[EventDraft, list[EntryDraft]]:
    legs = [
        Leg(AccountKey("t1", "commissions", "EUR"), D("0.35")),
        Leg(AccountKey("t1", "side_costs", "EUR"), D("100.02")),
        Leg(AccountKey("t1", "cash", "EUR"), D("-100.37")),
    ]
    return EventDraft("side_cost", DAY, "manual", {"amount": D("100.37")}), [
        build_entry(DAY, "eur costs", legs, {"EUR": D("11.2345")})
    ]


def test_deposit_withdrawal_round_trip(ledger: Engine) -> None:
    dep = post_deposit("t1", D("1000"), DAY, "manual", "b1")
    wd = post_withdrawal("t1", D("250"), DAY, "manual")
    with Session(ledger) as s, s.begin():
        ids = post(s, "paper", *dep)
        post(s, "paper", *wd)
    with Session(ledger) as s:
        assert load_entry(s, ids.entry_ids[0]) == dep.entries[0]
        event = s.get_one(EventRow, ids.event_id)
        assert (event.event_type, event.broker_id, event.payload["amount"]) == (
            "deposit",
            "b1",
            "1000.00",
        )
        # get-or-create: both events reuse the same two accounts
        assert s.scalar(select(func.count()).select_from(AccountRow)) == 2


def test_rounding_entry_round_trip(ledger: Engine) -> None:
    event, entries = _eur_entry_with_rounding()
    with Session(ledger) as s, s.begin():
        ids = post(s, "live", event, entries)
    with Session(ledger) as s:
        assert load_entry(s, ids.entry_ids[0]) == entries[0]
        assert s.get_one(EventRow, ids.event_id).payload == {"amount": "100.37"}


def test_dividend_and_fx_conversion_round_trip(ledger: Engine) -> None:
    div = post_dividend("t1", 42, D("15.355"), D("2.304"), "USD", D("11.2347"), DAY, "ibkr")
    rates = {"EUR": D("11.2345"), "USD": D("10.3812")}
    fx = post_fx_conversion("t1", D("1000"), "EUR", D("1083.47"), "USD", rates, DAY, "ibkr")
    with Session(ledger) as s, s.begin():
        div_ids = post(s, "paper", *div)
        fx_ids = post(s, "paper", *fx)
    with Session(ledger) as s:
        assert load_entry(s, div_ids.entry_ids[0]) == div.entries[0]
        assert load_entry(s, fx_ids.entry_ids[0]) == fx.entries[0]
        assert s.get_one(EventRow, fx_ids.event_id).payload["rates"]["USD"] == "10.3812"


def test_reversal_passes_guards(ledger: Engine) -> None:
    event, entries = _eur_entry_with_rounding()
    with Session(ledger) as s, s.begin():
        original = post(s, "paper", event, entries).entry_ids[0]
    reason = "Reversal: booked to the wrong trader"
    with Session(ledger) as s, s.begin():
        rev_id = post_reversal(s, original, date(2024, 1, 3), reason)
    with Session(ledger) as s:
        row = s.get_one(JournalEntryRow, rev_id)
        assert (row.reverses_entry_id, row.event_id, row.scenario) == (original, None, "paper")
        expected = reverse(load_entry(s, original), date(2024, 1, 3), reason)
        assert load_entry(s, rev_id) == expected
    with pytest.raises(ValueError, match="already reversed"), Session(ledger) as s, s.begin():
        post_reversal(s, original, date(2024, 1, 4), "again")
    with Session(ledger) as s, s.begin():  # reversing the reversal reinstates the original
        post_reversal(s, rev_id, date(2024, 1, 5), "Reinstate: reversal was a mistake")


def test_payload_decimals_and_dates_stored_as_strings(ledger: Engine) -> None:
    payload = {"amount": D("1.50"), "ex_date": date(2024, 3, 1), "lots": [D("2"), "x"], "n": 3}
    event = EventDraft("dividend", DAY, "manual", payload)
    with Session(ledger) as s, s.begin():
        ids = post(s, "live", event, [])
    with Session(ledger) as s:
        stored = s.get_one(EventRow, ids.event_id).payload
    assert stored == {"amount": "1.50", "ex_date": "2024-03-01", "lots": ["2", "x"], "n": 3}


def test_duplicate_broker_id_raises(ledger: Engine) -> None:
    dep = post_deposit("t1", D("10"), DAY, "ibkr", "dup")
    with Session(ledger) as s, s.begin():
        post(s, "live", *dep)
    with pytest.raises(IntegrityError), Session(ledger) as s, s.begin():
        post(s, "live", *dep)


def test_refuses_savepoint(ledger: Engine) -> None:
    dep = post_deposit("t1", D("10"), DAY, "manual")
    with (
        Session(ledger) as s,
        s.begin(),
        s.begin_nested(),
        pytest.raises(RuntimeError, match="top-level"),
    ):
        post(s, "live", *dep)
