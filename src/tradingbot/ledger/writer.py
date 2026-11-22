"""Persist posting drafts in the caller's top-level transaction (never a savepoint).

The database guards (migration 0003) check the entries at commit; the drafts are already
validated by `tradingbot.ledger.posting`, so a guard failure here means a bug or a conflict
(e.g. a duplicate broker id), and it is allowed to raise.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tradingbot.ledger.posting import AccountKey, EntryDraft, EventDraft, LineDraft, reverse
from tradingbot.ledger.tables import AccountRow, EventRow, JournalEntryRow, JournalLineRow


@dataclass(frozen=True)
class PostedIds:
    event_id: int
    entry_ids: tuple[int, ...]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


def _require_top_level(session: Session) -> None:
    if session.in_nested_transaction():
        raise RuntimeError("ledger entries must be written in the top-level transaction")


def account_id(session: Session, scenario: str, key: AccountKey) -> int:
    """Get or create the account (scenario, trader, kind, currency, instrument)."""
    session.execute(
        insert(AccountRow)
        .values(
            scenario=scenario,
            trader_id=key.trader_id,
            kind=key.kind,
            currency=key.currency,
            instrument_id=key.instrument_id,
        )
        .on_conflict_do_nothing(constraint="uq_accounts_identity")
    )
    instrument = (
        AccountRow.instrument_id.is_(None)
        if key.instrument_id is None
        else AccountRow.instrument_id == key.instrument_id
    )
    return session.execute(
        select(AccountRow.id).where(
            AccountRow.scenario == scenario,
            AccountRow.trader_id == key.trader_id,
            AccountRow.kind == key.kind,
            AccountRow.currency == key.currency,
            instrument,
        )
    ).scalar_one()


def _write_entry(
    session: Session,
    scenario: str,
    entry: EntryDraft,
    event_id: int | None,
    reverses_entry_id: int | None = None,
) -> int:
    row = JournalEntryRow(
        scenario=scenario,
        entry_date=entry.entry_date,
        description=entry.description,
        event_id=event_id,
        reverses_entry_id=reverses_entry_id,
    )
    session.add(row)
    session.flush()
    for line in entry.lines:
        session.add(
            JournalLineRow(
                entry_id=row.id,
                account_id=account_id(session, scenario, line.account),
                amount=line.amount,
                currency=line.currency,
                amount_sek=line.amount_sek,
                fx_rate_sek=line.fx_rate_sek,
                quantity=line.quantity,
            )
        )
    session.flush()
    return row.id


def post(
    session: Session, scenario: str, event: EventDraft, entries: Sequence[EntryDraft]
) -> PostedIds:
    """Insert the event and its entries; the caller commits."""
    _require_top_level(session)
    ev = EventRow(
        scenario=scenario,
        event_type=event.event_type,
        event_date=event.event_date,
        source=event.source,
        broker_account=event.broker_account,
        broker_id=event.broker_id,
        payload=_jsonable(event.payload),
    )
    session.add(ev)
    session.flush()
    ids = tuple(_write_entry(session, scenario, e, ev.id) for e in entries)
    return PostedIds(ev.id, ids)


def load_entry(session: Session, entry_id: int) -> EntryDraft:
    """Read a stored entry back as a draft."""
    entry = session.get_one(JournalEntryRow, entry_id)
    rows = session.execute(
        select(JournalLineRow, AccountRow)
        .join(AccountRow, JournalLineRow.account_id == AccountRow.id)
        .where(JournalLineRow.entry_id == entry_id)
        .order_by(JournalLineRow.id)
    ).all()
    lines = tuple(
        LineDraft(
            AccountKey(acc.trader_id, acc.kind, acc.currency, acc.instrument_id),
            line.amount,
            line.fx_rate_sek,
            line.amount_sek,
            line.quantity,
        )
        for line, acc in rows
    )
    return EntryDraft(entry.entry_date, entry.description, lines)


def post_reversal(session: Session, entry_id: int, entry_date: date, description: str) -> int:
    """Insert the reversing entry of a stored entry in its scenario; the caller commits.

    The reversal has no event (event_id NULL); `description` carries the reason. Reversing a
    reversal is allowed: it reinstates the original entry.
    """
    _require_top_level(session)
    original = session.get_one(JournalEntryRow, entry_id)
    already = session.scalar(
        select(JournalEntryRow.id).where(JournalEntryRow.reverses_entry_id == entry_id)
    )
    if already is not None:
        raise ValueError(f"entry {entry_id} is already reversed by entry {already}")
    draft = reverse(load_entry(session, entry_id), entry_date, description)
    return _write_entry(session, original.scenario, draft, None, reverses_entry_id=entry_id)
