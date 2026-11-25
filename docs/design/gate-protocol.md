# Phase 3 gate protocol (T3.7)

Decided 2026-11-25 by `decision-maker`, owner may override. Committed before any gate run. Makes `evaluation.md` precise; it does not weaken it.

## Already seen (bias)

Default-parameter runs over 2011-01-03..2026-11-20 on all non-benchmark instruments including stocks: trend CAGR 5.72% / max DD 18.02% / Sharpe 0.61; momentum 5.77% / 47.33% / 0.36; buy and hold 9.24% / 24.83% / 0.75; benchmark EUNL 13.13% / 29.95% / 0.87. Multi-trader 50/50 smoke run with limits: system 3.47% / 13.93% / 0.52. Phase 2 robustness reports also used this history. The out-of-sample window below is therefore pseudo out-of-sample; paper trading is the only true holdout. The report must print these numbers.

## Setup

- **Universe:** EUNL, XMEU, XACT-SVERIGE, IS3N, XGLE; no stocks. The same four without EUNL is diagnostic only.
- **Window:** 2011-01-03..2026-11-20, data snapshot pinned. 2008 is not covered and is stated as such.
- **Benchmark:** EUNL buy and hold `once`, same window, cash and costs.
- **Cash:** headline 100,000 SEK; also 25k, 50k and 250k (neutral levels, not the real budget). Other levels never rescue a fail; a pass applies only at passing levels contiguous with 100k.
- **Data correction:** XACT-SVERIGE dividends of 18.01 (2010-06-08), 13.90 (2011-06-09) and 14.43 SEK (2012-06-11), missing at the vendor, are added from issuer releases through `config/supplemental_dividends.yaml`; amended 2026-11-25 before any gate run.
- **Candidates:** trend (window 200) and momentum (lookback 126, skip 0, top_n 3), monthly, share 1, limits from `config/risk.yaml`. Risk-free rate 0; idle cash earns 0.
- **Cap:** the 40% symbol cap stays. top_n 3 is the smallest N with 1/N <= 0.40, a new hypothesis fixed before the run; top_n 1 is diagnostic only.
- **Stress costs:** SEK commission minimum 49, slippage 20 bps, FX fee doubled. IBKR fees are unconfirmed, so any pass is provisional.
- **OOS:** the last 30% of sessions, with fresh cash.

## Criteria

Each trader alone at share 1, enforced limits. The 50/50 pair is reported and cannot pass the gate. A trader passes only if all hold:

1. **Return:** CAGR >= benchmark - 1.0 percentage points, full and OOS.
2. **Drawdown:** full <= 0.75 x benchmark's; OOS strictly below it.
3. **Sharpe:** strictly above the benchmark's, unrounded, full and OOS.
4. **Stability:** grids trend 150/180/200/220/250; momentum lookback 63/126/189/252 x top_n 3/4. At least 75% of points meet 1-3, and the full-window CAGR range is <= 3.0 percentage points.
5. **Walk-forward** (5 years / 1 year, same grids): annualised chained return >= benchmark - 1.0 percentage points.
6. **Stress costs:** 1-3 hold.
7. **No rule 3 or 4 trip** in full or OOS, and all ledger checks clean.

A monitor verdict that differs from enforced, or a funding shortfall above 1%, goes to `decision-maker` and cannot turn a fail into a pass.

## Readings (fixed 2026-11-25 before any gate run)

OOS starts at session index int(0.7 n) of the XSTO sessions. Walk-forward picks by train Sharpe, annualised over first to last test session, the last partial fold counted. All seven criteria hold per cash level; levels must be contiguous with 100k. Criterion 6 ignores trips and criterion 7 covers base parameters and base costs in full and OOS; every other enforced trip (grid, stress, walk-forward train and test) is listed and flagged to `decision-maker` without changing a verdict. Shortfalls are flagged on all enforced runs incl. walk-forward train runs. The monitor is judged on all seven criteria and any difference is flagged. A failed ledger check aborts the gate (exit 1, no report) and is logged in the T3.7f report; a rerun needs unchanged protocol and configs. Criteria that were not run (pair, diagnostics) print "not run", never PASS or FAIL. `gate` refuses a dirty or unknown commit and needs the snapshot label committed beforehand with each instrument's last bar.

## Order of work

T3.7a this protocol and fixed configs; T3.7b benchmark must have a bar on the window's first session (single, multi, robustness; split and fold windows roll forward and share the start); T3.7c `once` retries unbought slots, each at most once; T3.7d real XACT-SVERIGE dividend golden test and recorded DB loader tests; T3.7e robustness with `--symbols`, every sub-run through the multi engine with enforced limits, and verdict code tested before the runs; T3.7f the run and the report.

## If nothing passes

- `phase-3-gate.md` records FAILED and Phase 4 does not start.
- One further batch on this data, at most three candidates, all specified and committed before any run: fixed allocation with periodic rebalancing, dual momentum, breakout. At most one free parameter each, no edits after seeing results. Same criteria, except Sharpe must exceed the benchmark by 0.10 on full and OOS.
- New ETFs only by an ex-ante rule (EU UCITS, broad asset class, history from 2011). No second fund on the same index to bypass the cap.
- If that fails, strategy research stops and a passive-benchmark recommendation goes under Blockers. Reopen only after at least 12 months of new data.
