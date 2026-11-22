# Ledger and accounting

### Principles

- Events are immutable. No record is edited or deleted. Errors are corrected only with reversing entries.
- The ledger is double-entry. Debits and credits of every entry must sum to zero.
- All amounts use `Decimal`, never `float`.
- Every foreign-currency amount is stored in both its original currency and SEK, at that day's rate.

The ledger needs PostgreSQL 15 or later (`NULLS NOT DISTINCT`); the project runs 18.

### Events

Deposit, withdrawal, order, fill, commission, FX conversion, dividend, foreign withholding tax, split or reverse split, and side costs (data, LLM API).

### Accounts per trader

- Cash (per currency)
- Positions (per symbol)
- Trading commissions
- FX conversion costs
- Side costs
- Realized P&L
- Dividends
- Withholding tax
- Allocated capital
- FX exchange (`fx_exchange`, per currency; clearing account for conversions)
- FX result (`fx_result`; executed rate versus fixing)
- Rounding (`rounding`; SEK per-line rounding residue)

The kinds and event types are closed lists frozen in migration 0003; a new one needs a new migration.

### Posting and balance rules

Amounts are signed (debit > 0, credit < 0), `Numeric(20,2)` in the account's own currency plus the SEK value at that day's rate. Broker values with more decimals are rounded HALF_UP to the minor unit by the poster (rule fixed in T3.2); the database never rounds.

Enforced in Postgres, checked at commit:

- Every entry has at least two lines.
- Each non-SEK currency nets to zero on its own and uses one `fx_rate_sek` per entry.
- The SEK total is zero. SEK is the numeraire, so SEK lines are covered by the total and a `rounding` line absorbs per-line rounding residue.
- A bare EUR/SEK pair is therefore rejected. Conversions go through `fx_exchange`. Example, 100 EUR to SEK at 11.00: cash EUR -100, fx_exchange EUR +100, fx_exchange SEK -1100, cash SEK +1100.
- Lines may only be added in the transaction that created the entry. Create entries in the top-level transaction: SQLAlchemy `begin_nested()` (a savepoint) around an entry makes its lines fail.

Position accounts hold cost basis in `amount` (instrument currency) and the share count in `quantity`. Quantity is required on position lines and forbidden elsewhere. Amount and quantity share a sign. A zero amount is allowed only on position lines with a non-zero quantity (splits).

### Posting rules

`tradingbot.ledger.posting` turns events into validated drafts (no DB, no clock); `tradingbot.ledger.writer` stores them in the caller's top-level transaction and creates accounts on first use.

- An entry belongs to one trader.
- Rounding: every amount is rounded HALF_UP to 0.01, and `amount_sek` = round2(amount × rate) exactly, with one rate per currency per entry. SEK lines must sum to zero by themselves. Only the rounding of foreign lines' SEK values may leave a residue, at most 0.005 per non-SEK line. It goes to one `rounding` SEK line, which is left out when the residue is zero. The rule that non-rounding SEK lines net to zero is enforced in code only; the database checks the SEK total.
- Deposit (SEK): cash +X, allocated_capital −X. Withdrawal: the reverse.
- Foreign-currency postings below use the day's SEK fixing for that currency; SEK needs none. Inputs must be finite. They live in `tradingbot.ledger.posting_cash`. Replayable and broker sources must pass `broker_id`, because the unique index covers non-null ids only.
- Commission (standalone): commissions(C) +X, cash(C) −X, with X > 0. Fill commissions are booked with the fill.
- Side cost (data, LLM API and so on): side_costs(C) +X, cash(C) −X, with X > 0. A label names the cost.
- Dividend (instrument currency): dividends −G, withholding_tax +W, cash +(G − W), with G > 0 and 0 ≤ W < G. The withholding line is left out when W = 0.
- Withholding tax reported on its own: withholding_tax +X, cash −X. A negative X is a refund (reclaim). A refund booked at a different fixing than the charge leaves the SEK difference in withholding_tax at historical SEK.
- FX conversion, A of X for B of Y: cash(X) −A, fx_exchange(X) +A, fx_exchange(Y) −B, cash(Y) +B. With d = round2(A × rX) − round2(B × rY) (rSEK = 1), it adds fx_result(SEK) +d and fx_exchange(SEK) −d, both left out when d = 0. An optional SEK fee adds fx_costs +F, cash(SEK) −F. Legs on the same account merge into one line. The fx_exchange accounts then net to zero in SEK, and fx_result holds the executed-vs-fixing difference (debit = loss).
- Reversal: every line negated with its original rate and `amount_sek`. The new entry sets `reverses_entry_id` and has `event_id` NULL (there is no reversal event type). The reason goes in the required description. An entry can be reversed once; reversing a reversal reinstates the original.

### Main tables

| Table | Purpose |
|---|---|
| `events` | All raw events, with broker IDs |
| `journal_entries` | Accounting entries (date, description, source event) |
| `journal_lines` | Debit and credit lines of each entry |
| `accounts` | Accounts, per trader |
| `orders` / `fills` | Orders and their executions |
| `traders` / `allocations` | Trader settings and budget shares over time |
| `prices` / `fx_rates` | Market data and FX rates |
| `snapshots` | Daily value of each trader and the whole system |
| `runs` | Each bot run, its status and errors |
| `risk_log` | Risk manager decisions and rejections |

### Two views

- **Management view:** performance and P&L per trader.
- **Tax view:** the whole account. In an ISK the flat tax (schablonskatt) is calculated and reported by the broker. With the current budget the account is below the 300,000 SEK tax-free level for 2026. A cost-basis module using the average-cost method (genomsnittsmetoden) is kept ready only for future non-ISK accounts.

### Daily reconciliation

Internal positions and cash are compared with the broker's records. Any difference raises an alert and halts trading until the cause is found.
