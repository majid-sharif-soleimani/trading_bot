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
- Fill (`tradingbot.ledger.posting_trade`, position state passed in, long only), notional N, commission K, average cost. BUY q: position +N (+q), commissions +K, cash −(N + K). SELL q ≤ held Q: position −B (−q) with B = basis if q = Q, else round2(basis × q / Q); cash +(N − K), commissions +K, realized_pnl −(N − B) (credit = gain). Zero lines are left out; selling more than held raises. Commission is expensed, not capitalised into the basis (management view; an ISK needs no basis). One rate per currency per entry means the position line is valued at the day's rate, so the position's SEK value is not historical SEK cost (known property). The position state is strict: basis = 0 exactly when quantity = 0, quantities have at most 8 decimals.
- Fill conversion (optional, same event, foreign instruments only): a second entry with exactly the lines of an FX conversion (BUY sells SEK and buys the instrument currency, SELL the reverse) and the SEK fee in `fx_costs`.
- Split or reverse split, n new shares per d old: Q′ = Q × n / d must be exact within 8 decimals. Entry 1 closes the old lot and opens the new one on the position account (−basis, −Q and +basis, +Q′), which nets to amount 0 and quantity Q′ − Q; two lines because every entry needs two. Entry 2, only when a fraction F = Q′ − floor(Q′) is left, is cash in lieu L: position −B_f (−F) with B_f = round2(basis × F / Q′) (all basis when F = Q′), cash +L, realized_pnl −(L − B_f). L is required exactly when F > 0. A 1:1 ratio is rejected.
- A partial removal (sell or cash in lieu) that would leave shares with zero basis (the rounded removed basis equals the whole basis) raises `partial removal would leave zero basis on N shares`. Fills are also cross-checked: the notional must be within 0.01 of round2(price × q), and a conversion's foreign amount must equal N + K (BUY) or N − K (SELL). Quantities in payloads are canonical fixed-point strings without trailing zeros.
- Known property: a closed foreign position keeps a SEK residual, because the FX effect on the holding is valued at each day's rate and is not realised into `fx_result`. The FX revaluation below includes it.
- Reversal: every line negated with its original rate and `amount_sek`. The new entry sets `reverses_entry_id` and has `event_id` NULL (there is no reversal event type). The reason goes in the required description. An entry can be reversed once; reversing a reversal reinstates the original.

### Backtest runs

- `tradingbot.backtest.multi_ledger` (pure) turns a multi-trader result into ordered postings: one deposit per trader with capital and one for `unallocated` on the first session, then per session dividends and splits, fills, and capital transfers. A transfer between `unallocated` and a trader (share change) is two single-trader postings on the same day: the giver's withdrawal, then the taker's deposit. Market and internal parts are separate fill events. Dividends carry no withholding; foreign amounts use the session's quote.
- Broker ids: `<run>:<day>:<symbol>:<trader>:<internal|market|dividend|split>` and `<run>:<day>:SEK:<trader>:<deposit|withdrawal>`; the `unallocated` side of a transfer is `<run>:<day>:SEK:<trader>:contra` (at most one transfer per trader and day); a repeated dividend or split on the same day gets `:2` and so on. An id over 64 characters (the column width) raises; `check_broker_id_length` finds it before a run.
- Reconciliation folds cash per currency and shares per symbol from the posted lines and compares them every session with each trader's book, `unallocated` (start plus its transfers) and, summed, the simulator. The session's commissions and FX fees, summed over traders, must equal the simulator's market fills. The first difference raises with run, day, trader, account and both values.
- Reconciliation does not cover cost basis, `realized_pnl`, `dividends`, `fx_exchange`, `fx_result`, the split of costs between traders beyond its effect on cash, or any SEK value and rate of a foreign line. Tests pin those.
- `tradingbot.backtest.multi_store` checks the instrument ids against the stored instruments, reconciles, then writes the postings and the risk decisions under scenario `backtest:<run>` in the caller's top-level transaction. A run id that is already stored raises before anything is written.
- Not representable, so recording raises and stores nothing: a fractional split lot whose cash in lieu rounds to 0.00 (1 share at 4.00, split 1001:1000), and a partial removal whose rounded basis is the whole basis (1 share at 0.40, split 100:1, then 99 sold).

### Snapshots and the P&L identity

- `snapshots` (migration 0005): NAV, cash, positions and net capital in SEK at each close, per scenario, session and trader, including `unallocated`; `trader_id` NULL is the whole system. Each value is rounded HALF_UP on its own, so NAV may differ by 0.01 from cash plus positions. Rows are unique and append-only. `store_run` takes the engine's market data and writes them in its transaction.
- `tradingbot.backtest.multi_pnl` (pure) folds the posted lines and values them with bars, splits and fixings. Per trader and session: NAV - net capital = booked P&L (minus `amount_sek` of every account except cash, position and allocated_capital) + FX revaluation (amount x rate - `amount_sek` over foreign cash and positions, closed ones included) + unrealised price gain ((shares x close - cost) x rate). Nothing is rounded, so the identity is checked exactly, which is stricter than 0.01 per foreign account. The system is the sum of the traders and `unallocated`.
- The identity alone only proves that the entries balance. So it also raises, with run, day and trader, if a foreign line is not at that day's fixing, if a sale or cash in lieu does not remove average cost, or if net capital (the deposited start plus the engine's transfers), booked dividends (the engine's events) or NAV (rounded to 0.01) are not the engine's. Not detected: amounts moved between the other booked kinds of one trader.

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
