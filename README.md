# trading_bot

Personal automated trading bot for Swedish, European and global (UCITS ETF) markets, with pluggable strategies, a central risk manager, a double-entry ledger and P&L reporting.

Status: project skeleton exists (packages and a smoke test); no functionality yet.

## Planned features

- Several independent traders, each with its own strategy, universe, schedule and budget
- Central risk manager with drawdown limits, position caps, a cost filter and a kill switch
- Double-entry ledger in SEK with daily broker reconciliation
- Backtest engine that runs the same strategy code as paper and live trading
- IBKR (ISK) adapter, paper account first
- Local web dashboard with an order approval queue and alerts

## Documentation

- [`docs/PLAN.md`](docs/PLAN.md): goal, decisions, phases and how to resume work
- [`docs/PROGRESS.md`](docs/PROGRESS.md): current phase, next task and log
- [`docs/phases/`](docs/phases/): tasks and exit gates per phase
- [`docs/design/`](docs/design/): architecture, contracts, ledger, risk, backtest and more

## How to run

```
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
scripts/check.sh   # ruff, mypy and pytest
```

This project is not financial or tax advice.
