# Ledger and accounting

### Principles

- Events are immutable. No record is edited or deleted. Errors are corrected only with reversing entries.
- The ledger is double-entry. Debits and credits of every entry must sum to zero.
- All amounts use `Decimal`, never `float`.
- Every foreign-currency amount is stored in both its original currency and SEK, at that day's rate.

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
