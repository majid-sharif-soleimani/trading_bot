# Exploratory strategy study: protocol

Fixed 2026-11-25 before any return was computed. Requested by the owner, which overrides the "no further strategy tests" rule for this study only. It is exploratory: the Phase 3 gate stays FAILED, nothing here can pass it, and a winner is only a candidate for paper trading. Only data availability (first and last dates) was checked beforehand. Known bias: published returns of most of these methods, and the MSCI/iShares figures of the factor ETFs, were read before this protocol was written.

## Rules

- Published rules, no parameter tuning, no edits after results. Every method is reported. Data end: 2026-10-31 (monthly). Data after 2026-11-20 is not used.
- Primary window of each method: from the first full month after its publication (or ETF launch) with data. The earlier period is shown separately and judged by nothing.
- Data: Yahoo daily adjusted closes (dividends reinvested, fund costs included), month-end values; Kenneth French library (value weighted, gross). Cash: 13-week T-bill (`^IRX`, previous month-end rate / 12).
- Trading cost: 0.25% of every amount traded (one way) for rule-based portfolios. French portfolios: fixed yearly drag of 1.00% (momentum) or 0.35% (others). ISK tax and broker minimums are left out: they hit all methods about equally (ISK is tax free up to 300,000 SEK in 2026).
- Currency: ETF group in SEK (Riksbank fixings); the rest in USD, the currency of the assets.

## Methods

| Id | Method | Rule | Benchmark | Primary start |
|---|---|---|---|---|
| E1 | Core + momentum | 70% EUNL, 30% IS3R, rebalanced each January | EUNL | 2014-11 |
| E2-E5 | Momentum IS3R, quality IS3Q, minimum volatility IQQ0, value IS3S | buy and hold | EUNL | 2014-11 (IQQ0 2013-01) |
| T6a | Faber GTAA | 20% each VFINX, VGTSX, VGSIX, VFITX, PCRIX; monthly, held if above its 10-month average (total return), else cash | world proxy | 2007-03 |
| T6b | Faber on stocks | world proxy if above its 10-month average, else cash | world proxy | 2007-03 |
| T7 | Dual momentum (GEM) | if 12-month return of VFINX > cash: better of VFINX and VGTSX by 12 months, else VBMFX; monthly | world proxy | 2014-12 |
| T9 | Permanent portfolio | 25% VFINX, VUSTX, GC=F, cash; each January | world proxy | 2000-10 |
| T10 | All Weather | 30% VFINX, 40% VUSTX, 15% VFITX, 7.5% GC=F, 7.5% PCRIX; each January | world proxy | 2014-12 |
| T12 | Volatility-managed stocks | VFINX weight = min(1, mean of past monthly realised variance / last month's), rest cash; expanding mean, at least 60 months | VFINX | 2017-07 |
| L8 | Trend following, live fund | AQMIX; RYMFX shown as well | world proxy | 2010-02 (RYMFX 2007-04) |
| F2 | Momentum | French top decile of 12-2 returns | US market | 1993-04 |
| F3 | Quality | French top quintile of operating profitability | US market | 2013-05 |
| F4 | Low volatility | French lowest quintile of variance | US market | 2006-03 |
| F5 | Value | French top quintile of book-to-market | US market | 1992-07 |
| F11 | Formula approximation (Greenblatt, Piotroski) | French 5x5 corner: highest book-to-market and highest profitability | US market | 2006-01 |

World proxy: 60% VFINX + 40% VGTSX, rebalanced monthly without cost. Not testable here: futures systems (Carver), day trading. Approximate: L8, F11. US mutual funds stand in for ETFs that an EU investor could buy.

## Measures and verdicts

CAGR, volatility, Sharpe (over cash), maximum drawdown on month-ends, yearly active return, Newey-West t (6 lags) of monthly active returns, one-sided p, Holm correction over the 17 primary tests (E1-E5, T6a, T6b, T7, T9, T10, T12, L8 AQMIX, F2-F5, F11; RYMFX is not counted). Crisis returns: 2000-09..2002-09, 2007-11..2009-02, 2020-02..2020-03, 2022.

- **BEATS, significant:** CAGR and Sharpe above the benchmark and Holm p < 0.05.
- **BEATS, not significant:** CAGR and Sharpe above the benchmark, Holm p >= 0.05. Could be luck.
- **SAFER:** CAGR below the benchmark, Sharpe above it or maximum drawdown at most 0.6 x the benchmark's.
- **FAILS:** everything else.

Expectation written down now: several SAFER, few or no significant BEATS.

## Amendment after the first run (2026-11-25): data defect, no rule change

The first run's E rows used corrupt Yahoo prices. IS3R, IS3Q and IS3S have daily moves of 20 to 31% in both directions from 2014-10-14 to 2014-11-24, IQQ0 from 2013-02-18 to 2013-04-18 (a mixed price scale), so their start values were wrong. Checks: the 10-year USD return of IS3R from the same data is 14.62% a year against 14.66% published by iShares, so later data is sound; the other series show no such moves and match known yearly returns. Correction, applied mechanically: an ETF starts with the first full month after its last daily move above 15% in its first year (IS3R, IS3Q, IS3S, E1: 2014-12; IQQ0: 2013-05). The first run's numbers are kept in the report. Only the E rows change.
