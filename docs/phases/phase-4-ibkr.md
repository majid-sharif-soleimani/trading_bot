# Phase 4 — IBKR connection

**Goal:** the full daily run flow working against the IBKR paper account, with reconciliation.
**Requires:** Phase 3 gate. An IBKR paper account (owner).
**Read first:** `docs/design/execution.md`, `docs/design/contracts.md` (Broker), `docs/design/ledger.md` (Reconciliation).

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

All tasks in this phase need both reviews.

## Tasks

- [ ] **T4.1 Gateway setup and health check** — runbook for IB Gateway in paper mode; connection check that reports "login needed". Done when: health check passes and fails correctly. Review: F+E · Model: S
- [ ] **T4.2 Account and contracts** — `IbkrBroker`: account summary, positions, contract lookup by ISIN, exchange and currency. Done when: tested against the paper account and recorded fixtures. Review: F+E · Model: S
- [ ] **T4.3 Orders** — limit orders with a price buffer, status tracking, idempotency keys, paper-only guard. Done when: a duplicate run sends no duplicate order. Review: F+E · Model: O
- [ ] **T4.4 Fills and cash import** — fills, commissions, dividends and cash activity into the ledger. Done when: one week of paper activity posts correctly. Review: F+E · Model: O
- [ ] **T4.5 Reconciliation** — daily comparison of ledger and broker; halts trading on any difference. Done when: an injected difference halts the next run. Review: F+E · Model: O
- [ ] **T4.6 Run orchestrator** — the 9-step run from `execution.md`, with a dry-run mode. Done when: a full cycle completes on paper. Review: F+E · Model: O

## Gate

- One complete cycle on paper with no errors and a clean reconciliation.
- Both reviewers approve the phase. Result saved to `docs/results/phase-4-gate.md`.
