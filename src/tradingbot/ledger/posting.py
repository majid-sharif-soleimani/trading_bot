"""Posting rules: business events -> balanced journal entry drafts (pure; no DB, no clock).

Every draft is validated against the rules the database enforces (docs/design/ledger.md), so a
draft that constructs is accepted by the T3.1 guards. Amounts are signed: debit > 0.
One rule is stricter than the database and enforced in code only: non-rounding SEK lines must
net to zero by themselves (the database checks only the SEK total).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, NamedTuple

from tradingbot.ledger.tables import ACCOUNT_KINDS, EVENT_TYPES

SEK = "SEK"
CENT = Decimal("0.01")
HALF_CENT = Decimal("0.005")


def round2(value: Decimal) -> Decimal:
    """Round HALF_UP to the minor unit (0.01)."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def finite(value: Decimal, what: str) -> Decimal:
    """Return value, or raise ValueError if it is NaN, sNaN or infinite (before any rounding)."""
    if not value.is_finite():
        raise ValueError(f"{what} is not finite ({value})")
    return value


def rounded_amount(value: Decimal, what: str) -> Decimal:
    """Finite check, then HALF_UP to 0.01."""
    return round2(finite(value, what))


def positive_amount(value: Decimal, what: str) -> Decimal:
    """Like `rounded_amount`, but the rounded value must be > 0."""
    x = rounded_amount(value, what)
    if x <= 0:
        raise ValueError(f"{what} must be positive ({value})")
    return x


def rate_for(currency: str, fx_rate_sek: Decimal | None, what: str) -> Decimal:
    """Validated SEK rate for `currency` (1 for SEK, which takes none or 1)."""
    if currency == SEK:
        if fx_rate_sek is not None and (not fx_rate_sek.is_finite() or fx_rate_sek != 1):
            raise ValueError(f"{what}: SEK takes no fx rate or 1 ({fx_rate_sek})")
        return Decimal(1)
    if fx_rate_sek is None:
        raise ValueError(f"{what}: no fx rate given for {currency}")
    if not fx_rate_sek.is_finite() or fx_rate_sek <= 0:
        raise ValueError(f"{what}: fx rate for {currency} must be positive ({fx_rate_sek})")
    return fx_rate_sek


def max_places(value: Decimal, places: int) -> bool:
    """True if `value` has at most `places` decimals (finite values only)."""
    exp = value.as_tuple().exponent
    return isinstance(exp, int) and -exp <= places


@dataclass(frozen=True)
class AccountKey:
    """Identity of an account within a scenario (the scenario is given to the writer)."""

    trader_id: str
    kind: str
    currency: str
    instrument_id: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in ACCOUNT_KINDS:
            raise ValueError(f"unknown account kind {self.kind!r}")
        if len(self.currency) != 3 or not self.currency.isalpha() or not self.currency.isupper():
            raise ValueError(f"bad currency {self.currency!r}")
        if (self.kind == "position") != (self.instrument_id is not None):
            raise ValueError(f"{self.kind} account: instrument_id only and always on positions")


@dataclass(frozen=True)
class LineDraft:
    account: AccountKey
    amount: Decimal
    fx_rate_sek: Decimal
    amount_sek: Decimal
    quantity: Decimal | None = None

    @property
    def currency(self) -> str:
        return self.account.currency


@dataclass(frozen=True)
class EntryDraft:
    entry_date: date
    description: str
    lines: tuple[LineDraft, ...]

    def __post_init__(self) -> None:
        validate_entry(self)


@dataclass(frozen=True)
class EventDraft:
    event_type: str
    event_date: date
    source: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    broker_id: str | None = None
    broker_account: str = ""

    def __post_init__(self) -> None:
        if self.event_type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {self.event_type!r}")


class Posting(NamedTuple):
    event: EventDraft
    entries: tuple[EntryDraft, ...]


@dataclass(frozen=True)
class Leg:
    """Input to `build_entry`: an unrounded amount (and quantity) on one account."""

    account: AccountKey
    amount: Decimal
    quantity: Decimal | None = None


def merge_legs(legs: Sequence[Leg]) -> list[Leg]:
    """One leg per account, in order of first appearance; legs that cancel out are dropped.

    Quantities add up too; a leg with a non-zero quantity survives a zero amount. A position
    leg whose quantities cancel while its amount does not raises; one where both cancel is dropped.
    """
    totals: dict[AccountKey, tuple[Decimal, Decimal | None]] = {}
    for leg in legs:
        amt, qty = totals.get(leg.account, (Decimal(0), None))
        if leg.quantity is not None:
            qty = (qty or Decimal(0)) + leg.quantity
        totals[leg.account] = (amt + leg.amount, qty)
    for acc, (a, q) in totals.items():
        if q == 0 and a != 0:
            raise ValueError(f"{acc.kind} legs: quantity nets to zero but amount is {a}")
    return [Leg(acc, a, q) for acc, (a, q) in totals.items() if a != 0 or q]


def _check_line(line: LineDraft, where: str) -> None:
    acc, amt, qty, rate = line.account, line.amount, line.quantity, line.fx_rate_sek
    for name, v in (("amount", amt), ("amount_sek", line.amount_sek), ("fx_rate_sek", rate)):
        if not v.is_finite():
            raise ValueError(f"{where}: {name} is not finite ({v})")
    if not (max_places(amt, 2) and max_places(line.amount_sek, 2)):
        raise ValueError(f"{where}: amounts must be rounded to 0.01 ({amt}, {line.amount_sek})")
    if rate <= 0 or not max_places(rate, 10):
        raise ValueError(f"{where}: fx_rate_sek must be positive with <= 10 decimals ({rate})")
    if acc.currency == SEK and (rate != 1 or line.amount_sek != amt):
        raise ValueError(f"{where}: SEK line needs fx 1 and amount_sek = amount")
    if line.amount_sek != round2(amt * rate):
        raise ValueError(f"{where}: amount_sek {line.amount_sek} != round2({amt} * {rate})")
    if (acc.kind == "position") != (qty is not None):
        raise ValueError(f"{where}: quantity only and always on position lines")
    if qty is not None:
        if not qty.is_finite() or qty == 0 or not max_places(qty, 8):
            raise ValueError(f"{where}: quantity must be finite, non-zero, <= 8 decimals ({qty})")
        if amt != 0 and (qty > 0) != (amt > 0):
            raise ValueError(f"{where}: quantity {qty} and amount {amt} differ in sign")
    elif amt == 0:
        raise ValueError(f"{where}: zero amount only on position lines")


def validate_entry(entry: EntryDraft) -> None:
    """Raise ValueError if the database would reject this entry."""
    where = f"entry {entry.description!r} {entry.entry_date}"
    if len(entry.lines) < 2:
        raise ValueError(f"{where}: needs at least two lines (has {len(entry.lines)})")
    traders = {line.account.trader_id for line in entry.lines}
    if len(traders) > 1:
        raise ValueError(f"{where}: spans several traders {sorted(traders)}")
    foreign = sum(1 for line in entry.lines if line.currency != SEK)
    sums: dict[str, Decimal] = {}
    rates: dict[str, set[Decimal]] = {}
    for i, line in enumerate(entry.lines):
        _check_line(line, f"{where} line {i}")
        if line.account.kind == "rounding" and (
            line.currency != SEK or abs(line.amount) > HALF_CENT * foreign
        ):
            raise ValueError(f"{where} line {i}: rounding line must be SEK within 0.005/FX line")
        sums[line.currency] = sums.get(line.currency, Decimal(0)) + line.amount
        rates.setdefault(line.currency, set()).add(line.fx_rate_sek)
    for ccy, total in sums.items():
        if ccy != SEK and total != 0:
            raise ValueError(f"{where}: {ccy} lines sum to {total}, not zero")
        if len(rates[ccy]) > 1:
            raise ValueError(f"{where}: {ccy} uses several fx rates {sorted(rates[ccy])}")
    total_sek = sum((line.amount_sek for line in entry.lines), Decimal(0))
    if total_sek != 0:
        raise ValueError(f"{where}: SEK total is {total_sek}, not zero")
    plain_sek = sum(
        (ln.amount for ln in entry.lines if ln.currency == SEK and ln.account.kind != "rounding"),
        Decimal(0),
    )
    if plain_sek != 0:
        raise ValueError(f"{where}: non-rounding SEK lines sum to {plain_sek}, not zero")


def build_entry(
    entry_date: date,
    description: str,
    legs: Sequence[Leg],
    rates: Mapping[str, Decimal] | None = None,
) -> EntryDraft:
    """Round legs to 0.01, value them in SEK at one rate per currency, absorb the residue.

    All legs belong to one trader (entries never span traders). `rates` maps each non-SEK
    currency to its SEK rate. The rounded SEK legs must sum to exactly zero; only the per-line
    rounding of the foreign legs' SEK values may leave a residue. It is bounded by 0.005 per
    non-SEK line (larger raises ValueError) and goes to one `rounding` SEK line of that trader,
    appended last and omitted when the residue is zero.
    """
    rates = dict(rates or {})
    for ccy, rate in rates.items():
        if not rate.is_finite() or rate <= 0:
            raise ValueError(f"{description}: fx rate for {ccy} must be positive ({rate})")
    if rates.get(SEK, Decimal(1)) != 1:
        raise ValueError(f"{description}: SEK rate must be 1")
    rates[SEK] = Decimal(1)
    lines: list[LineDraft] = []
    for leg in legs:
        ccy = leg.account.currency
        if ccy not in rates:
            raise ValueError(f"{description}: no fx rate given for {ccy}")
        amount = round2(finite(leg.amount, f"{description}: {leg.account.kind} amount"))
        rate = rates[ccy]
        lines.append(LineDraft(leg.account, amount, rate, round2(amount * rate), leg.quantity))
    sek_total = sum((ln.amount for ln in lines if ln.currency == SEK), Decimal(0))
    if sek_total != 0:
        raise ValueError(f"{description}: SEK legs sum to {sek_total}, not zero")
    foreign = [ln for ln in lines if ln.currency != SEK]
    residue = -sum((ln.amount_sek for ln in foreign), Decimal(0))
    if abs(residue) > HALF_CENT * len(foreign):
        raise ValueError(f"{description}: SEK residue {residue} exceeds rounding bound")
    if residue != 0:
        key = AccountKey(legs[0].account.trader_id, "rounding", SEK)
        lines.append(LineDraft(key, residue, Decimal(1), residue))
    return EntryDraft(entry_date, description, tuple(lines))


def reverse(entry: EntryDraft, entry_date: date, description: str) -> EntryDraft:
    """Negate every line with the original rates and SEK amounts (the writer links the ids).

    Reversals have no event, so `description` must state the reason for the correction.
    """
    if not description.strip():
        raise ValueError("a reversal needs a description stating the reason")
    lines = tuple(
        LineDraft(
            line.account,
            -line.amount,
            line.fx_rate_sek,
            -line.amount_sek,
            None if line.quantity is None else -line.quantity,
        )
        for line in entry.lines
    )
    return EntryDraft(entry_date, description, lines)


def _capital_move(
    event_type: str,
    sign: int,
    trader_id: str,
    amount: Decimal,
    day: date,
    source: str,
    broker_id: str | None,
) -> Posting:
    x = round2(finite(amount, f"{event_type} amount"))
    if x <= 0:
        raise ValueError(f"{event_type}: amount must be positive ({amount})")
    payload = {"trader_id": trader_id, "amount": str(x), "currency": SEK}
    event = EventDraft(event_type, day, source, payload, broker_id)
    legs = [
        Leg(AccountKey(trader_id, "cash", SEK), sign * x),
        Leg(AccountKey(trader_id, "allocated_capital", SEK), -sign * x),
    ]
    return Posting(event, (build_entry(day, f"{event_type.capitalize()} {x} SEK", legs),))


def post_deposit(
    trader_id: str, amount: Decimal, day: date, source: str, broker_id: str | None = None
) -> Posting:
    """Deposit (SEK): cash +X, allocated_capital -X."""
    return _capital_move("deposit", 1, trader_id, amount, day, source, broker_id)


def post_withdrawal(
    trader_id: str, amount: Decimal, day: date, source: str, broker_id: str | None = None
) -> Posting:
    """Withdrawal (SEK): cash -X, allocated_capital +X."""
    return _capital_move("withdrawal", -1, trader_id, amount, day, source, broker_id)
