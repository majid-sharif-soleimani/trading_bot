# Phase 2 — Strategies and backtest

**Goal:** a trustworthy single-trader backtest engine with a realistic cost model and verified metrics.
**Requires:** Phase 1 gate.
**Read first:** `docs/design/contracts.md` (Strategy), `docs/design/strategies.md`, `docs/design/backtest.md`, `docs/design/evaluation.md` (Metrics).

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

## Tasks

- [x] **T2.1 Strategy contract** — `Strategy` protocol, `MarketSnapshot` that only exposes data up to `as_of`, `TargetPortfolio` validation (long only, sum ≤ 1). Done when: a test proves future data is unreachable. Review: F+E · Model: S
- [ ] **T2.2 First strategies** — buy and hold, trend (moving average), momentum; parameters from config. Done when: unit tests on synthetic series give the expected weights. Review: F+E · Model: S
- [ ] **T2.3 Cost model** — commission (percent and minimum), FX conversion, slippage; all configurable. Done when: golden tests written with `finance-reviewer` pass. Review: F+E · Model: O
- [ ] **T2.4 Simulator and engine** — `SimBroker` and a day-by-day engine: schedule, next-open fills, cash per currency, FX. Done when: a hand-checked 3-month scenario matches exactly. Review: F+E · Model: O
- [ ] **T2.5 Metrics** — CAGR, max drawdown, recovery time, Sharpe, Sortino, Calmar, profit factor, turnover, cost share. Done when: golden test with known values passes. Review: F+E · Model: S
- [ ] **T2.6 Backtest CLI and report** — `tradingbot backtest`: HTML report with benchmark comparison. Done when: report generated for all three strategies. Review: E · Model: S
- [ ] **T2.7 Robustness tools** — out-of-sample split, walk-forward, parameter sweep, crisis-period breakdown. Done when: each tool produces a report section. Review: F+E · Model: S

## Gate

- Engine verified by golden tests and the hand-checked scenario.
- `finance-reviewer` confirms no look-ahead and a complete cost model. Result saved to `docs/results/phase-2-gate.md`.
- Strategy profitability is not judged here; that is the Phase 3 gate.
