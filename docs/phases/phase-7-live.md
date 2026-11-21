# Phase 7 — Live trading

**Goal:** real money in the IBKR ISK, small amount, every order approved by hand.
**Requires:** Phase 6 gate and the owner's explicit go-ahead.
**Read first:** `docs/design/execution.md`, `docs/design/risk.md`, `docs/design/risks.md` (Open questions).

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

All tasks in this phase need both reviews.

## Tasks

- [ ] **T7.1 Account and open questions** — owner opens the ISK; answers to the open questions in `risks.md` are recorded (fees, data costs, API support). Done when: every open question has an answer. Review: F · Model: S
- [ ] **T7.2 Live configuration** — live mode behind an explicit setting and a confirmation step; approval `manual` for all traders; tighter limits. Done when: live mode cannot start by accident. Review: F+E · Model: O
- [ ] **T7.3 First live run** — supervised run; reconcile against the broker statement. Done when: ledger matches the statement exactly. Review: F+E · Model: O
- [ ] **T7.4 Monthly live reviews** — one review per month in `docs/results/live-YYYY-MM.md`. Stays `[~]` while live. Review: F · Model: O

## Gate

- Several months performing as expected.
- Owner decides whether any trader may move to automatic approval. Result saved to `docs/results/phase-7-gate.md`.
