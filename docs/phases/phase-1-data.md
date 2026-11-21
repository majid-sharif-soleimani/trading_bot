# Phase 1 — Data

**Goal:** reliable daily prices, FX rates and exchange calendars for the initial universe, stored in PostgreSQL.
**Requires:** Phase 0 gate.
**Read first:** `docs/design/contracts.md` (Market data), `docs/design/backtest.md` (Data).

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

## Tasks

- [x] **T1.1 Market domain models** — `Instrument` (symbol, ISIN, exchange, currency), `Bar`, `FxRate`; tables `instruments`, `prices`, `fx_rates` with migration. Done when: models and migration tested. Review: E · Model: S
- [ ] **T1.2 Price source adapter** — `MarketData` protocol and a free daily-bar adapter (adjusted for dividends and splits). Done when: tested against recorded fixtures, adjustment verified on a known split. Review: F+E · Model: S
- [ ] **T1.3 FX rate source** — daily EUR/SEK and USD/SEK from an official source (Riksbank or ECB, decided in the task). Done when: rates stored, weekends and holidays handled. Review: F+E · Model: S
- [ ] **T1.4 Exchange calendars** — wrapper over `exchange_calendars` for Stockholm and the European exchanges in the universe. Done when: trading days and close times tested. Review: F+E · Model: S
- [ ] **T1.5 Data sync and quality** — `tradingbot data sync`: incremental and idempotent; quality report for gaps, zero or negative prices, outlier jumps. Done when: a second run changes nothing; report generated. Review: E · Model: S
- [ ] **T1.6 Initial universe** — propose UCITS ETFs and the benchmark in `config/universe.yaml`, with ISIN, exchange and currency. Needs owner approval. Done when: owner approves and data is complete. Review: F · Model: O

## Gate

- Complete history for every instrument (target: 10 years or the longest available).
- Quality report clean or every exception explained.
- `finance-reviewer` signs off on adjustments, FX and calendars. Result saved to `docs/results/phase-1-gate.md`.
