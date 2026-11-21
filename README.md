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

### Database (local)

```
cp .env.example .env            # set TRADINGBOT_DB_PASSWORD
docker compose up -d            # PostgreSQL on 127.0.0.1:5432
alembic upgrade head            # URL from TRADINGBOT_DATABASE_URL, else settings + password
```

`TRADINGBOT_DATABASE_URL` (optional) overrides the URL used by Alembic; otherwise it is built from
settings plus the password from `.env` or the keyring.

DB tests are marked `db` and skipped unless `TRADINGBOT_TEST_DATABASE_URL` points at a separate
database whose name ends in `_test` (the fixture refuses anything else). Create it once:

```
docker compose exec db createdb -U tradingbot tradingbot_test
export TRADINGBOT_TEST_DATABASE_URL=postgresql+psycopg://tradingbot:<password>@127.0.0.1:5432/tradingbot_test
pytest
```

CI runs them against a Postgres service container.

This project is not financial or tax advice.

## Configuration

Non-secret settings live in `config/settings.yaml` and traders in `config/traders.yaml`. Any setting can be overridden with `TRADINGBOT_*` environment variables (nested with `__`) or a git-ignored `.env` (see `.env.example`). Secrets such as the DB password and IBKR credentials come from the OS keyring (`tradingbot.keyring_store`) or `.env`, never from the YAML files.
