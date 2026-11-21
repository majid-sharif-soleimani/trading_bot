# Dashboard, alerts and security

### Local web dashboard

- FastAPI, Jinja2 templates, HTMX and Plotly. Bound to `localhost` only.
- Pages: overview, each trader, orders and approval queue, ledger, reconciliation, risk log, runs and errors.
- Kill switch button.

### Alerts

Shown in the dashboard: run errors, reconciliation differences, IBKR login needed, drawdown limit reached, and orders awaiting approval.
Linux desktop notifications can be added if needed.

### Security

- Keys and passwords live only in the OS keyring. No secret in code, config files or git.
- Dashboard on localhost only, with no outside access.
- Read-only access for analytics; trading access only for the execution layer.
- Regular database backups.
