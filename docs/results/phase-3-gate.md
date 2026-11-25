# Phase 3 gate review

- **Date:** 2026-11-25
- **Reviewer:** finance-reviewer (full phase review)
- **Gate run:** commit `1a0f7a7`, snapshot `2026-11-20:bars=42560:fx=5500:bd3b0a7a6d6c`, protocol `docs/design/gate-protocol.md`; evidence hashes, numbers and limits (pseudo out-of-sample, unconfirmed costs, 2008 not covered) in [backtest-2026-11-25.md](backtest-2026-11-25.md)
- **Verdict:** FAILED

| Criterion | Verdict |
|---|---|
| At least one trader passes the backtest gate, net of costs | FAIL. Trend and momentum fail at 25k, 50k, 100k and 250k SEK. At 100,000 SEK both fail criteria 1 (return), 3 (Sharpe), 4 (stability), 5 (walk-forward), 6 (stress costs) and 7 (trips). Only criterion 2 (drawdown) holds. |
| Ledger reconciles every session | Holds for every one of the 1,624 trader runs (recorded, reconciled, P&L-checked; a failed check would have aborted the run). The 60 benchmark runs use the single-strategy engine and are not ledger-checked. |

The reviewer recomputed criteria 1-7 from the runs (the set of failed criteria equal in 16 of 16 combinations of candidate, cash level and limits), re-ran the 100k trend and momentum runs, revalued them independently, and found nothing that could turn the fail into a pass or wrongly produce it.

## Phase 2 items Phase 3 had to handle

| # | Item | Status |
|---|---|---|
| 1 | Map fills to ledger events, separate scenario | Handled: recorder and reconciliation; storing is opt-in |
| 2 | ETF-only evidence | Handled: candidates use five ETFs; stocks were loaded but not traded |
| 3 | Fix minors 2 and 6 before comparisons | Handled (T3.7b, T3.7c) |
| 4 | 2008 not covered | Handled: stated |
| 5 | Confirm IBKR fees | OPEN, carried forward; stress costs are not a substitute |
| 6 | Risk rules between target and broker | Handled |
| 7 | SEB-A 2009 rights issue | OPEN, carried forward; no stocks were traded |
| 8 | Engine items | PARTLY: `NoProceedsError` done; open: `fx.view` and per-decision snapshot rebuilds, split-ratio snapping |

## Consequence

Protocol, "If nothing passes": Phase 4 does not start. Decision on the retry batch and the recommendation: `docs/PROGRESS.md` (Decisions, Blockers).
