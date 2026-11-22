# Progress

Updated by Claude at the end of every task. Plan: [`PLAN.md`](PLAN.md).

## Now

- **Current phase:** 2 — Backtest
- **Current task:** T2.5
- **Last updated:** 2026-11-22

## Phase status

Status values: Not started · In progress · Gate review · Done · Blocked

| Phase | Status | Tasks done | Gate result |
|---|---|---|---|
| 0 Setup | Done | 5/5 | PASS ([review](results/phase-0-gate.md)) |
| 1 Data | Done | 6/6 | PASS ([review](results/phase-1-gate.md)) |
| 2 Backtest | In progress | 4/7 | — |
| 3 Ledger and risk | Not started | 0/7 | — |
| 4 IBKR | Not started | 0/6 | — |
| 5 Dashboard | Not started | 0/5 | — |
| 6 Paper trading | Not started | 0/3 | — |
| 7 Live | Not started | 0/4 | — |
| 8 LLM trader | Not started | 0/4 | — |
| 9 Extensions | Not started | — | — |

## Blockers

None.

## Decisions and changes

Record any change to the plan here, newest first: date, what changed, why.

| Date | Change | Reason |
|---|---|---|
| 2026-11-22 | Costs in `config/costs.yaml` (assumed IBKR-like defaults: 0.05% commission, min 10 SEK / 3 EUR / 3 GBP / 10 CHF, cap 1% of notional; slippage 10 bps; FX fee 0.002%, min 20 SEK), to confirm against the IBKR ISK schedule. A fill at the open of D uses the FX fixing for D; decisions use D-1 | Exact ISK fees still an open question (risks.md); fixing published after the decision time (T2.3) |
| 2026-11-22 | Universe approved by owner: EUNL (benchmark, MSCI World), XMEU, XACT Sverige, IS3N, XGLE; stocks INVE-B, VOLV-B, HM-B, SEB-A. ATCO-A replaced by HM-B (Yahoo adj_close misses ~7% of redemption cash). Sync drops zero-volume bars on non-trading days; per-instrument `history_start` (XMEU 2009-01-02, VOLV-B 2008-01-02); adj_close revisions below 1e-5 relative ignored | Owner decisions; Yahoo data defects found in review (T1.6) |
| 2026-11-21 | Sync refetches full price history per instrument (adj_close is fetch-date dependent) and upserts only changed rows; FX incremental with 10-day overlap; universe from `config/universe.yaml` with `source_symbol` kept in config only; CLI via `typer` 0.29.2 | Idempotent re-runs, revisions visible, no vendor detail in the schema (T1.5) |
| 2026-11-21 | Calendars via `exchange_calendars` 4.13.2 keyed by MIC (XSTO, XETR, XLON, XAMS, XPAR, XSWX); session times in UTC; fixed start 2005-01-01, rolling end ~1 year ahead; pandas/numpy pinned as transitive deps | Maintained holiday and early-close rules; UTC is unambiguous across DST (T1.4) |
| 2026-11-21 | FX source is the Riksbank SWEA API (SEKEURPMI, SEKUSDPMI; SEK per 1 unit); lookup uses the latest fixing on or before the day, max 7 days stale, inverse pair as 1/rate at 10 decimals | Official SEK fixing quoted directly, no EUR cross needed (T1.3) |
| 2026-11-21 | `daily_bars` returns `list[Bar]` instead of a pandas DataFrame; Yahoo adapter undoes split adjustment to give raw OHLC | No pandas dependency, Decimal end to end; Bar wants as-traded prices (T1.2) |
| 2026-11-21 | Security doc: DB password may come from a git-ignored `.env` for local dev, besides the keyring | Docker Compose needs it to initialise Postgres; matches CLAUDE.md (Phase 0 gate finding 1) |
| 2026-11-21 | Plan v2: split into phases with progress tracking | Allow resuming any phase at any time |

## Log

One line per finished task, newest first.

| Date | Task | Result | Commit |
|---|---|---|---|
| 2026-11-22 | T2.4 Simulator and engine | `backtest/engine.py` `run_backtest` (pure, in-memory): decision after close of D on `once/daily/weekly/monthly` schedule (last session of week/month plus first session), fill at next session's raw open via `fill_costs` with the fill-day FX fixing (fallback <= 7 days, logged); decisions see bars and FX only up to D (`FxTable.view`); sizing floor(w·V/(close·FX)) on raw prices, sells before buys, buys reduced to fit cash, cash per currency never negative; missing bar: carry last close, no trade, pending order deferred once-noted, cancelled by a new decision, `unfilled_at_end`. `sim_broker.py` (positions + cash per currency, raises on oversell, no-proceeds sell skipped). `corporate_actions.py`: dividends (credited on ex-date to holders at previous close, instrument currency, no withholding) and splits (pending orders rescaled, fraction cashed out, last close rescaled), derived from adj/raw factor. Hand-checked 3-month scenario (deferral, dividend, FX fallback, reduced buy, sell) matches exactly. finance-reviewer REJECT (pending orders not rescaled on split) then APPROVE in round 2; eng-reviewer APPROVE. Deferred: no-proceeds skip matches the costs.py error text (use an exception subclass); split test named for a buy checks a sell; O(n²) `fx.view`/snapshot rebuild per decision; Fraction snapping of split ratios; smoke-test `derive_corporate_actions` on a real stored series before Phase 2 runs; FillCosts-to-ledger mapping in Phase 3. | this commit |
| 2026-11-22 | T2.3 Cost model | `backtest/costs.py`: pure `fill_costs` (keyword-only args) -> frozen `FillCosts`; commission min(max(rate·N, min), max_rate·N) per MIC in trade currency with optional `default_commission`; adverse slippage bps, fill price unrounded; FX fee max(rate·SEK amount, min) in SEK on N ± commission; each component rounded to 0.01 HALF_UP; SEK trade needs fx 1; SELL with no proceeds raises. Strict pydantic Decimal config from `config/costs.yaml` via public `decimal_yaml_loader`. 14 golden cases defined by finance-reviewer pass. finance-reviewer and eng-reviewer APPROVE; minor fixes applied in one round. Deferred: shared strict-Decimal type, GBX vs GBP quotes for XLON (T2.4 data layer), exchange/clearing fees, stamp duty and FTT (per-MIC buy tax later). | this commit |
| 2026-11-22 | T2.2 First strategies | `strategies/`: `buy_and_hold` (equal weight or fixed config weights, max 6 dp), `trend` (1/N slot while last adj_close > SMA of `window`=200 bars), `momentum` (top `top_n` by adj_close return over `lookback`=126 bars, optional `skip`, ties by symbol, start <= 0 ineligible); equal slots 1/N rounded down to 6 dp, residual cash; strict pydantic params; dict registry `build_strategy(name, params, universe)`; debug log for skipped symbols; windows count bars. finance-reviewer and eng-reviewer APPROVE; minor fixes applied in one round. For T2.4: trade buy_and_hold once only (no periodic rebalance); engine enforces no trade on stale/missing bars. | this commit |
| 2026-11-22 | T2.1 Strategy contract | `strategies/base.py`: `Strategy` protocol (caller passes `as_of == market.as_of`), `MarketSnapshot` (drops bars after as_of at construction, immutable tuples, order/uniqueness checked on the full input, `has_bar_on` raises for future days, no FX), `PositionsView` (long only, Decimal), `TargetPortfolio` (Decimal weights in [0,1], exact sum <= 1 with Inexact trapped, unhashable). Tests prove future data is unreachable. eng-reviewer APPROVE; finance-reviewer REJECT (inexact 28-digit weight sum, e.g. 7 x 1/7 accepted) then APPROVE in round 2. Deferred: redundant localcontext in `cash_weight`, linear `has_bar_on` scan, toy test strategy doubles as harness. | this commit |
| 2026-11-22 | Phase 1 gate | PASS by finance-reviewer, no blocking findings; 7 minor findings deferred and 8 items for Phase 2 (FX D-1 timing, missing bars, dividends, raw vs adj prices, snapshot date, benchmark start, selection bias, FX fallback); see results/phase-1-gate.md. | this commit |
| 2026-11-22 | T1.6 Initial universe | `config/universe.yaml` (5 UCITS ETFs incl. benchmark flag, 4 XSTO large caps), each ISIN/MIC/currency checked against issuer or exchange pages and Yahoo. Sync: filler-bar drop, `history_start` cut, adj_close noise tolerance, exactly-one-benchmark validation. 46 remaining quality exceptions explained in `results/phase-1-data-exceptions.md`. Second sync writes and deletes 0; 186 tests pass against Postgres. finance-reviewer REJECT then APPROVE (round 2) and APPROVE (round 3, after owner swapped ATCO-A for HM-B); eng-reviewer APPROVE on the sync change. Owner approved the list. Deferred: state the spin-off check in the universe header; Xetra Oct-3 calendar question; IBKR symbol mapping (INVE.B form). | 14e5b24 |
| 2026-11-21 | T1.5 Data sync and quality | `tradingbot data sync` / `data quality` (typer): universe loader (validates via Instrument, rejects duplicates/unknown keys), price upsert quantized to 8 dp with IS DISTINCT FROM and inserted vs revised counts, FX incremental, dedupe + 1000-row chunks (also in store_fx_rates), per-instrument commit and failure isolation, CLI exit codes. Quality report (Markdown, `reports/`): gaps, extra bars, non-positive/invalid bars, adj jumps >25%, unmatched raw jumps (possible split), staleness, FX gaps >7 days. Second sync writes 0 rows (DB test). eng-reviewer APPROVE; minor fixes applied in one round (broad per-item catch, tracebacks, ISIN clash message). Deferred: DB-backed tests for build_report stale/extra/FX gap, CLI test against a real empty DB. Docs update landed in a follow-up commit. | 5abb36b |
| 2026-11-21 | T1.4 Exchange calendars | `data/calendars.py` over exchange_calendars 4.13.2: `trading_days`, `is_trading_day`, `session_open`/`session_close` (UTC, early closes), strict `previous`/`next_trading_day`, `CalendarError` for unknown MIC, bad range, out of bounds or non-session. Tests checked against the library: Swedish holidays, XSTO vs XETR on Midsummer Eve, UK bank holidays, DST close shift, XSTO and XLON half days, all six MICs, year boundary. finance-reviewer and eng-reviewer APPROVE; minor fixes applied in one round (pins, narrow exceptions, fixed start, tests). Deferred: typed Protocol instead of Any for the calendar object; bump the pin yearly for one-off closures. | this commit |
| 2026-11-21 | T1.3 FX rate source | `FxSource` protocol (shared `DataSourceError`), Riksbank SWEA adapter (Decimal parsing, malformed rows fail the call), `store_fx_rates` idempotent upsert (writes only on change, RETURNING count), `fx_rate` lookup (no look-ahead, 7-day staleness, inverse pair). Synthetic fixtures incl. Midsummer gap; DB tests pass on local test DB. finance-reviewer and eng-reviewer APPROVE; minor findings deferred: dedupe and chunk upsert batches, quantize before insert and log revised rates (T1.5); fixing published ~16:15 Stockholm, so decision-time callers must use D-1 (document before Phase 2); explicit rounding mode; reject negative max_stale_days; parse_constant for NaN; Easter gap and inverse look-ahead tests. | this commit |
| 2026-11-21 | T1.2 Price source adapter | `PriceSource` protocol (daily_bars -> list[Bar]) and Yahoo chart-JSON adapter (stdlib urllib, injected fetch and clock): raw OHLC rebuilt by undoing all splits up to today, adj_close passed through, exchange-local dates, unfinished current-day bar dropped, bad rows skipped with warnings. Fixtures (AAPL 4:1 split real values, others synthetic). finance-reviewer and eng-reviewer APPROVE in round 2; minor findings deferred (full download from start to today on every call, consider caching; adj_close depends on fetch date, handle in T1.5 storage). | this commit |
| 2026-11-21 | T1.1 Market domain models | Frozen dataclasses Instrument (ISIN Luhn, ISO currency, MIC), Bar (raw OHLC + adj_close, Decimal), FxRate (quote per base); tables instruments/prices/fx_rates with check and unique constraints; migration 0002 (up/down, compare_metadata clean, db tests pass). eng-reviewer APPROVE; minor findings deferred (enforce Decimal/finite in Bar/FxRate, DB CHECKs for currency format, document `source` and upsert rule, private validate_currency, adj_close docstring). | this commit |
| 2026-11-21 | Phase 0 gate | PASS by eng-reviewer, no blocking findings; 6 minor findings deferred (see results/phase-0-gate.md). | this commit |
| 2026-11-21 | T0.5 Database | compose.yaml (postgres:18.3, loopback-only, password from env), SQLAlchemy Base with naming convention, database_url/make_engine (password from settings or keyring, hidden in str), Alembic with empty 0001 migration, db test fixture (skips unless URL set and DB name ends in _test), CI postgres service. Deps: SQLAlchemy 2.0.58, psycopg[binary] 3.3.9, alembic 1.20.1. eng-reviewer APPROVE after fixes; minor findings deferred (env.py use make_engine, stronger naming-convention test). | this commit |
| 2026-11-21 | T0.4 Settings and secrets | AppSettings (YAML + TRADINGBOT_ env + .env, loopback-only dashboard), TraderConfig/TradersFile with Decimal-exact YAML parsing, keyring helper, config templates, .env.example (fake values). Deps: pydantic 2.14.4, pydantic-settings 2.16.3, PyYAML 6.0.4, keyring 25.7.0. eng-reviewer APPROVE; minor findings deferred (reject non-finite Decimals in params, tests for precedence/localhost/KeyringError, per-account budget rule). | this commit |
| 2026-11-21 | T0.3 Quality tooling | ruff (E,F,W,I,B,UP,SIM,RUF), mypy with strict flags for domain/ledger/risk, pytest strict config, scripts/check.sh, GitHub Actions CI. eng-reviewer APPROVE; minor findings deferred (SHA-pin actions, pip cache, per-library ignore_missing_imports later). | this commit |
| 2026-11-21 | T0.2 Project skeleton | pyproject (dev pins: pytest 9.2.0, ruff 0.17.6, mypy 2.4.1), src/tradingbot with 12 subpackages, smoke tests. eng-reviewer APPROVE; 4 minor findings deferred (setuptools pin, single-source version, auto-discover modules in smoke test). | this commit |
| 2026-11-21 | T0.1 Planning docs in the repo | Docs, subagents, resume command, README, CLAUDE.md and .gitignore added. Docs only, no reviewer run. | Initial commit |
