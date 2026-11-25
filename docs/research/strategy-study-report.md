# Exploratory strategy study: report (2026-11-25)

Protocol: [strategy-study-protocol.md](strategy-study-protocol.md) (registered in commit `328cae5` before any return was computed; amended after a data defect). Script: `research/strategy_study.py`. Combined SHA-256 of the cached inputs: `b44b6a998fa85b4dd25e98cf60f7e68d95ea6413997ca4530b5869a1ac42ce99`. Independent review (finance-reviewer): CHANGES_REQUESTED, all computations matched its own replication of 14 rows to the printed precision; its findings are applied below and in the protocol. The owner asked for this study; the Phase 3 gate result is unchanged. Not financial advice.

## Conclusion

- **No method beats its benchmark with statistical support.** The lowest corrected p-value is 0.81 (F2, raw one-sided 0.048, not evidence among 17 tests).
- "BEATS, not significant" (E1, E3, F3) is not a claim. E1 leads by 0.50 percentage points a year (t 0.78). E3 leads by 0.02 points (t 0.01) and loses if it starts one month later. F3 leads by 0.65 points (t 0.50).
- The only return advantage above one percentage point a year is momentum (E2 +1.6, F2 +2.8; CAGR difference), with Sharpe about equal to the market's, and value F5 (+1.7), with a deeper drawdown. Both can be luck.
- Timing and multi-asset rules (T6a, T6b, T7, T9, T10, T12) all earned less than stocks. T6b and T9 had clearly smaller drawdowns in 2000-2002 and 2007-2009 and a better Sharpe. T6a only cuts drawdown (a static 35/65 world/cash mix earns the same with a higher Sharpe).
- Not tested: futures systems (Carver) and day trading. Approximate: L8 (live funds), F11 (a Kenneth French corner portfolio).

## Results (final run)

## Primary windows

| Id | Method | Window | CAGR | Bench | Sharpe | Bench | Max DD | Bench | Active/yr | t | Holm p | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| E1 | Core + momentum 70/30 | 2015-01..2026-10 | 13.75% | 13.25% | 0.88 | 0.86 | 17.04% | 17.48% | 0.47% | 0.78 | 1.00 | BEATS, not significant |
| E2 | Momentum ETF | 2015-01..2026-10 | 14.86% | 13.25% | 0.85 | 0.86 | 16.64% | 17.48% | 1.74% | 0.88 | 1.00 | FAILS |
| E3 | Quality ETF | 2014-12..2026-10 | 13.54% | 13.52% | 0.89 | 0.88 | 17.74% | 17.48% | 0.00% | 0.01 | 1.00 | BEATS, not significant |
| E4 | Minimum volatility ETF | 2013-05..2026-10 | 11.22% | 14.67% | 0.88 | 1.01 | 15.25% | 17.48% | -3.32% | -1.50 | 1.00 | FAILS |
| E5 | Value ETF | 2014-12..2026-10 | 12.47% | 13.52% | 0.74 | 0.88 | 25.62% | 17.48% | -0.73% | -0.26 | 1.00 | FAILS |
| T6a | Faber GTAA (5 assets) | 2007-03..2026-10 | 4.22% | 8.54% | 0.42 | 0.51 | 13.26% | 54.01% | -5.11% | -1.85 | 1.00 | SAFER |
| T6b | Faber on world stocks | 2007-03..2026-10 | 6.88% | 8.54% | 0.55 | 0.51 | 15.63% | 54.01% | -2.27% | -0.78 | 1.00 | SAFER |
| T7 | Dual momentum (GEM) | 2014-12..2026-10 | 6.73% | 10.88% | 0.41 | 0.66 | 19.99% | 25.06% | -4.03% | -2.13 | 1.00 | FAILS |
| T9 | Permanent portfolio | 2000-10..2026-10 | 6.90% | 7.42% | 0.75 | 0.43 | 15.13% | 54.01% | -1.43% | -0.52 | 1.00 | SAFER |
| T10 | All Weather | 2014-12..2026-10 | 5.61% | 10.88% | 0.46 | 0.66 | 20.64% | 25.06% | -5.58% | -2.22 | 1.00 | FAILS |
| T12 | Volatility-managed stocks | 2017-07..2026-10 | 11.50% | 14.67% | 0.72 | 0.79 | 19.57% | 23.96% | -3.25% | -1.80 | 1.00 | FAILS |
| L8 | Trend futures, live AQMIX | 2010-02..2026-10 | 4.53% | 11.39% | 0.35 | 0.73 | 24.43% | 25.06% | -6.91% | -1.75 | 1.00 | FAILS |
| L8b | Trend futures, live RYMFX | 2007-04..2026-10 | 1.37% | 8.48% | 0.03 | 0.50 | 30.41% | 54.01% | -7.67% | -1.76 | n/a | SAFER |
| F2 | Momentum top decile | 1993-04..2026-09 | 13.68% | 10.89% | 0.58 | 0.60 | 51.69% | 50.31% | 3.76% | 1.67 | 0.81 | FAILS |
| F3 | Quality top quintile | 2013-05..2026-09 | 14.82% | 14.17% | 0.90 | 0.85 | 23.87% | 24.84% | 0.55% | 0.50 | 1.00 | BEATS, not significant |
| F4 | Low volatility quintile | 2006-03..2026-09 | 11.05% | 11.16% | 0.78 | 0.65 | 36.80% | 50.31% | -0.56% | -0.35 | 1.00 | SAFER |
| F5 | Value top quintile | 1992-07..2026-09 | 12.79% | 11.11% | 0.58 | 0.61 | 58.53% | 50.31% | 2.37% | 1.05 | 1.00 | FAILS |
| F11 | Formula approximation | 2006-01..2026-09 | 8.06% | 11.24% | 0.35 | 0.66 | 79.42% | 50.31% | 1.84% | 0.29 | 1.00 | FAILS |

## Earlier window (before publication or launch)

| Id | Window | CAGR | Bench | Sharpe | Bench | Max DD | Bench |
|---|---|---|---|---|---|---|---|
| T6a | 2003-06..2007-02 | 13.53% | 17.56% | 1.51 | 1.73 | 5.75% | 4.16% |
| T6b | 1997-03..2007-02 | 9.55% | 7.90% | 0.56 | 0.35 | 16.61% | 44.69% |
| T7 | 1997-05..2014-11 | 12.40% | 6.64% | 0.82 | 0.34 | 20.10% | 54.01% |
| T10 | 2002-08..2014-11 | 8.49% | 8.84% | 1.01 | 0.53 | 14.87% | 54.01% |
| T12 | 1985-02..2017-06 | 9.35% | 10.27% | 0.53 | 0.51 | 37.62% | 50.97% |
| F2 | 1927-01..1993-03 | 16.83% | 10.02% | 0.64 | 0.40 | 76.65% | 83.65% |
| F3 | 1963-07..2013-04 | 10.84% | 9.99% | 0.42 | 0.37 | 50.27% | 50.31% |
| F4 | 1963-07..2006-02 | 10.61% | 10.72% | 0.43 | 0.37 | 42.66% | 46.51% |
| F5 | 1926-07..1992-06 | 13.26% | 9.97% | 0.43 | 0.40 | 88.25% | 83.65% |
| F11 | 1963-07..2005-12 | 13.67% | 10.67% | 0.40 | 0.37 | 88.95% | 46.51% |

## Crises (method / benchmark total return)

| Id | 2000-09..2002-09 | 2007-11..2009-02 | 2020-02..2020-03 | 2022 |
|---|---|---|---|---|
| E1 | n/a | n/a | -14.11% / -15.47% | -5.98% / -5.97% |
| E2 | n/a | n/a | -11.05% / -15.47% | -5.98% / -5.97% |
| E3 | n/a | n/a | -13.54% / -15.47% | -7.33% / -5.97% |
| E4 | n/a | n/a | -11.72% / -15.47% | 4.09% / -5.97% |
| E5 | n/a | n/a | -19.26% / -15.47% | 3.58% / -5.97% |
| T6a | n/a | -9.81% / -54.01% | -3.83% / -20.46% | -6.77% / -17.24% |
| T6b | -11.27% / -43.63% | -11.60% / -54.01% | -8.00% / -20.46% | -10.80% / -17.24% |
| T7 | 1.38% / -43.63% | -13.39% / -54.01% | -19.62% / -20.46% | -16.87% / -17.24% |
| T9 | -0.89% / -43.63% | -5.69% / -54.01% | -1.41% / -20.46% | -11.57% / -17.24% |
| T10 | n/a | -11.16% / -54.01% | -1.29% / -20.46% | -18.23% / -17.24% |
| T12 | -35.78% / -44.84% | -26.83% / -50.97% | -14.49% / -19.62% | -15.89% / -18.24% |
| L8 | n/a | n/a | 5.15% / -20.46% | 35.47% / -17.24% |
| L8b | n/a | 12.61% / -54.01% | -0.36% / -20.46% | 14.74% / -17.24% |
| F2 | -49.49% / -44.99% | -51.38% / -50.31% | -15.72% / -20.22% | -13.37% / -19.92% |
| F3 | -37.17% / -44.99% | -42.83% / -50.31% | -16.50% / -20.22% | -17.27% / -19.92% |
| F4 | -9.67% / -44.99% | -36.80% / -50.31% | -17.72% / -20.22% | -1.48% / -19.92% |
| F5 | -20.44% / -44.99% | -55.65% / -50.31% | -37.93% / -20.22% | -1.88% / -19.92% |
| F11 | 61.16% / -44.99% | -31.91% / -50.31% | -41.12% / -20.22% | -23.27% / -19.92% |


## Earlier runs, kept for transparency

First run (E rows wrong, corrupt prices and 0% cash):

| E1 | Core + momentum 70/30 | 2014-11..2026-10 | 13.67% | 13.72% | 1.03 | 1.06 | 17.04% | 17.48% | -0.00% | -0.01 | 1.00 | FAILS |
| E2 | Momentum ETF | 2014-11..2026-10 | 13.38% | 13.72% | 0.86 | 1.06 | 16.64% | 17.48% | 0.15% | 0.06 | 1.00 | FAILS |
| E3 | Quality ETF | 2014-11..2026-10 | 11.56% | 13.72% | 0.85 | 1.06 | 18.13% | 17.48% | -1.78% | -0.93 | 1.00 | FAILS |
| E4 | Minimum volatility ETF | 2013-01..2026-10 | 9.91% | 15.18% | 0.66 | 1.21 | 23.08% | 17.48% | -4.18% | -1.64 | 1.00 | FAILS |
| E5 | Value ETF | 2014-11..2026-10 | 12.60% | 13.72% | 0.89 | 1.06 | 25.62% | 17.48% | -0.79% | -0.29 | 1.00 | FAILS |

Second run (hand-set ETF starts, 0% cash):

| E1 | Core + momentum 70/30 | 2014-12..2026-10 | 14.04% | 13.52% | 1.06 | 1.04 | 17.04% | 17.48% | 0.50% | 0.83 | 1.00 | BEATS, not significant |
| E2 | Momentum ETF | 2014-12..2026-10 | 15.21% | 13.52% | 1.01 | 1.04 | 16.64% | 17.48% | 1.81% | 0.92 | 1.00 | FAILS |
| E3 | Quality ETF | 2014-12..2026-10 | 13.54% | 13.52% | 1.05 | 1.04 | 17.74% | 17.48% | 0.00% | 0.01 | 1.00 | BEATS, not significant |
| E4 | Minimum volatility ETF | 2013-05..2026-10 | 11.22% | 14.67% | 1.06 | 1.16 | 15.25% | 17.48% | -3.32% | -1.50 | 1.00 | FAILS |
| E5 | Value ETF | 2014-12..2026-10 | 12.47% | 13.52% | 0.88 | 1.04 | 25.62% | 17.48% | -0.73% | -0.26 | 1.00 | FAILS |

All non-E rows are identical in the three runs, except T9 and T10 in the last decimals (gold dates).
