# Project structure and libraries

### Folder layout

```
trading-bot/
├── pyproject.toml
├── config/
│   ├── traders.yaml
│   └── settings.yaml
├── src/tradingbot/
│   ├── domain/          # models and contracts (Strategy, Broker, ...)
│   ├── data/            # data sources, calendars, FX rates
│   ├── strategies/      # trend.py, momentum.py, buy_and_hold.py
│   ├── traders/         # loading and running traders
│   ├── coordinator/     # budget allocation and netting
│   ├── risk/            # risk rules
│   ├── execution/       # target-to-order conversion
│   ├── brokers/         # ibkr.py, sim.py, manual.py
│   ├── ledger/          # ledger, accounts, reconciliation
│   ├── backtest/        # backtest engine and cost model
│   ├── metrics/         # evaluation metrics and reports
│   ├── dashboard/       # FastAPI app and templates
│   └── cli.py           # run, backtest, reconcile, ... commands
├── migrations/          # Alembic
├── tests/
└── deploy/
    ├── tradingbot.service
    └── tradingbot.timer
```

### Libraries

| Purpose | Library |
|---|---|
| IBKR connection | `ib_async` |
| Data analysis | `pandas`, `numpy` |
| Free data | IBKR historical data, `yfinance` |
| Exchange calendars | `exchange_calendars` |
| Metrics and reports | `quantstats` |
| Database | PostgreSQL, `SQLAlchemy`, `psycopg`, `Alembic` |
| Validation and settings | `pydantic`, `pydantic-settings`, `PyYAML` |
| Dashboard | `FastAPI`, `Jinja2`, HTMX, `plotly` |
| Secrets | `keyring` |
| CLI | `typer` |
| Logging | `structlog` |
| Testing | `pytest`, `hypothesis` |
| LLM (later phase) | Official Anthropic SDK |

PostgreSQL runs locally or in Docker.
