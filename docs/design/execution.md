# Execution with IBKR and scheduling

### IBKR

- Connect through IB Gateway, running and logged in on the host computer, using the `ib_async` library.
- Paper account only at first. Switching to live requires an explicit setting and manual confirmation.
- IB Gateway periodically requires a fresh login with two-factor authentication. The bot checks the connection before each run and raises a dashboard alert when a login is needed.
- Orders are limit orders with a configurable price buffer.

### Scheduling

- Run with a `systemd timer` using `Persistent=true`, so a missed run is caught up after the computer wakes.
- The bot runs after the relevant market closes (Stockholm at about 17:30).
- Preconditions: on mains power and online.

### One run, step by step

1. Health check: database, broker connection, fresh data, yesterday's reconciliation.
2. Update data and fetch new fills and cash activity from the broker.
3. Record them in the ledger and reconcile.
4. For each trader scheduled today: compute the target portfolio.
5. Coordinator: convert weights to quantities and net orders.
6. Risk manager: apply rules.
7. Orders marked "auto" are sent. Orders marked "manual" go to the dashboard approval queue.
8. Record the daily snapshot and build the report.
9. Record the run result and alert on any error.
