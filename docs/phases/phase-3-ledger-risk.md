# Phase 3 — Ledger, risk and multiple traders

**Goal:** several traders running together in backtest, through the coordinator, the risk manager and a double-entry ledger.
**Requires:** Phase 2 gate.
**Read first:** `docs/design/multi-trader.md`, `docs/design/gate-protocol.md`, `docs/design/ledger.md`, `docs/design/risk.md`, `docs/design/contracts.md` (Trader), `docs/design/evaluation.md`.

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

All tasks in this phase need both reviews.

## Tasks

- [x] **T3.1 Ledger schema** — `accounts`, `events`, `journal_entries`, `journal_lines` with migration; invariants: every entry sums to zero, no update or delete. Done when: invariant tests pass, including a database-level guard. Review: F+E · Model: O
- [x] **T3.2 Posting rules** — fill, commission, FX conversion, dividend, withholding tax, deposit, withdrawal, side costs; SEK and original currency. Done when: golden entries pass for each event type. Review: F+E · Model: O
  - [x] T3.2a Core drafts, validation, rounding line, reversal, deposit/withdrawal, writer
  - [x] T3.2b Cash and FX events: commission, side cost, dividend with withholding, FX conversion with `fx_result`
  - [x] T3.2c Fills (average cost) with fill conversion and FX fee, splits with cash-in-lieu
- [x] **T3.3 Trader configuration** — load `traders.yaml` into `TraderConfig`, allocations over time. Done when: invalid configs are rejected with clear errors. Review: F+E · Model: S
- [x] **T3.4 Coordinator** — weights to quantities per trader, aggregation, netting, and attribution of netted fills back to each trader. Done when: netting and attribution tests pass. Review: F+E · Model: O
- [x] **T3.5 Risk manager** — rules 1 to 9 from `risk.md`, with `risk_log`. Done when: one test per rule, including an attempt to bypass each limit. Review: F+E · Model: O
  - [x] T3.5a Pure rules 1-9 (`check_targets`, `check_orders`) and `config/risk.yaml`
  - [x] T3.5b `risk_log` table (migration 0004), immutable, and writer for `RiskDecision`
- [x] **T3.6 Multi-trader backtest** — engine runs all enabled traders through coordinator, risk and ledger; daily snapshots; per-trader metrics. Done when: ledger reconciles with simulator state every day of the backtest. Review: F+E · Model: O
  - [x] T3.6a Cleanups (neutral `Side`, public `check_symbol`, `net_orders`) and 40% symbol cap on total capital
  - [x] T3.6b Pure funding at the open and cent-exact splits
  - [x] T3.6g Rule 4 liquidates to cash then latches (before T3.6c)
  - [x] T3.6c Pure multi-trader engine with parity test against `run_backtest`
  - [x] T3.6h Clip oversized SELLs over sessions (before T3.6d)
  - [x] T3.6d Ledger recorder and per-session reconciliation from ledger lines
  - [x] T3.6e Snapshots (migration 0005), per-trader and system metrics, P&L identity check
  - [x] T3.6i Multi-trader CLI and report, enforced and monitor runs (before T3.6f)
  - [x] T3.6f Dated allocations and capital transfers
- [~] **T3.7 Backtest evaluation** — run trend and momentum with robustness tools; write `docs/results/backtest-<date>.md`. Done when: report reviewed. Review: F · Model: O
  - [x] T3.7a Gate protocol and fixed configs
  - [x] T3.7b Benchmark bar required on the first session of every window
  - [x] T3.7c `once` retries unbought slots
  - [x] T3.7d Real dividend golden test, recorded DB loader tests
  - [~] T3.7e Robustness through the multi engine with limits, verdict code
  - [ ] T3.7f Gate run and report

## Gate

- Backtest gate in `docs/design/evaluation.md`: at least one trader passes, net of costs.
- Precise criteria: `docs/design/gate-protocol.md`. No trader passes → its "If nothing passes" procedure.
- Result saved to `docs/results/phase-3-gate.md`.
