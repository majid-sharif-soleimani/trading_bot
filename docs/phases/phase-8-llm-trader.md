# Phase 8 — LLM trader

**Goal:** an LLM-based trader with a small budget, under the same risk rules, profitable net of its API cost.
**Requires:** Phase 6 gate (can run alongside Phase 7).
**Read first:** `docs/design/strategies.md`, `docs/design/contracts.md` (Strategy), `docs/design/risk.md`.

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

## Tasks

- [ ] **T8.1 Design** — inputs, prompt, structured output mapped to `TargetPortfolio`, caching, audit trail, API cost posted as a side cost. Done when: design note approved. Review: F+E · Model: O
- [ ] **T8.2 Implementation** — LLM strategy via the official Anthropic SDK; every prompt and response stored for audit. Done when: deterministic tests with recorded responses pass. Review: F+E · Model: S
- [ ] **T8.3 Evaluation limits** — document why a historical backtest of an LLM is unreliable (the model may know the outcome from training data). Evaluation therefore relies on paper trading. Done when: note written. Review: F · Model: O
- [ ] **T8.4 Paper run** — small budget on paper for at least 3 months. Done when: monthly reviews exist. Review: F · Model: O

## Gate

- Paper gate in `docs/design/evaluation.md`, net of API cost.
- Result saved to `docs/results/phase-8-gate.md`.
