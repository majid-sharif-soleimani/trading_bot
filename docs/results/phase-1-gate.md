# Phase 1 gate review

- **Date:** 2026-11-22
- **Reviewer:** finance-reviewer
- **Commit reviewed:** 14e5b24
- **Verdict:** PASS

| Criterion | Verdict |
|---|---|
| Complete history for every instrument (10 years or the longest available) | PASS: every series covers more than 10 years. The shortest is IS3N, from 2014-06-11 (about 12.4 years, close to fund launch). EUNL starts 2009-09-25, its launch date. Both FX pairs run from 2005-01-03 to 2026-11-20. |
| Quality report clean, or every exception explained | PASS: a fresh sync gives 46 findings (43 gaps, 2 unmatched raw jumps, 1 adjusted jump), each grouped and explained in `results/phase-1-data-exceptions.md`. A second sync writes and deletes nothing. |
| finance-reviewer signs off on adjustments, FX and calendars | PASS, with the minor findings below |

Notes per criterion:

- **History.** The `history_start` cuts are justified: the XMEU 2008 bars have zero volume and sit at a different price level, and VOLV-B had a redemption split in 2007. The exceptions doc does not say why XACT-SVERIGE starts on 2009-01-02 (finding 3).
- **Adjustments.** The split undo was checked on the INVE-B 4:1 split (2021) and the HM-B 2:1 split (2010): raw prices step down and adj_close stays continuous. HM-B dividend ex-dates were checked against 1/(1 - d/P). The owner excluded ATCO-A because its adj_close misses redemption cash. The 25% `raw_jump_unmatched` threshold cannot catch 2-3% errors, so the redemption check was done by hand.
- **FX.** Riksbank SWEA fixings, SEK per 1 unit, parsed as Decimal. The lookup never looks ahead and allows 7 days of staleness. No FX gap is longer than 7 days.
- **Calendars.** `exchange_calendars` 4.13.2, keyed by MIC. The sync drops zero-volume filler bars on non-trading days. No calendar disagreements remain.

## Blocking findings

None.

## Minor findings (deferred)

1. The corporate-action check in the exceptions doc covers only VOLV-B and HM-B, not INVE-B or SEB-A. SEB had a large rights issue in 2009, and no raw or adjusted jump was flagged for it. That suggests Yahoo rescaled the pre-2009 "raw" prices without a split event. Check the 2009 rights issue and record the result. Until then, treat pre-event raw prices as not as-traded.
2. The Riksbank fixing is published at about 16:15 Stockholm time, and D-1 is not documented. `contracts.md` says `fx_rate(on)` returns the same-day fixing, which is look-ahead for any decision taken before 16:15. Document the rule and enforce it in the Phase 2 caller.
3. The exceptions doc does not explain why XACT-SVERIGE starts on 2009-01-02. Add one line: vendor limit or fund change.
4. Xetra, 3 October 2011-2013: the calendar marks German Unity Day as a session, and Yahoo has no bars. Check the `exchange_calendars` XETR rule and add a local override if the library is wrong. The gaps are harmless meanwhile.
5. `docs/PROGRESS.md`: the T1.5 and T1.6 log rows and the T1.6 decision row were in the Phase status table. Fixed in the gate commit.
6. The Yahoo adapter requests `events=div` but discards the dividends, so no dividend cash flow is stored (see Phase 2 item 3).
7. Deferred from T1.6: state the spin-off check in the universe header; map symbols to IBKR form (`INVE.B`); cross-check against a second source (IBKR) before live money.

## Items Phase 2 must handle

1. **FX timing.** A decision taken before about 16:15 Stockholm time on day D uses the previous publication day's fixing. Fills and ledger entries use the trade-date fixing once it is published. Add a test that a decision on D cannot read D's rate.
2. **Missing bars.** On a trading day with no bar, carry the last value forward and do not trade that instrument. If the next open has no bar, defer the order; never fill at a stale price.
3. **Dividends.** A backtest uses adj_close (total return) or raw prices plus cash dividends, never both. The ledger books dividends as cash, so XACT-SVERIGE and the stocks need stored dividend events or dividends derived from the adj/raw ratio. Add a golden test against one known dividend.
4. **Fills and sizing** use raw open prices × FX. Signals may use adj_close. Do not mix the two in P&L.
5. **adj_close depends on the fetch date.** Compute returns from ratios within one snapshot, and record the sync date or data snapshot with each backtest result.
6. **Benchmark.** Comparisons start on or after 2009-09-25 (first EUNL bar) and are net of costs. Hold the benchmark in EUR and convert to SEK with the same FX rule as the strategy.
7. **Selection bias.** Stock-only results are biased upwards and are not gate evidence; gate decisions rest on the ETFs.
8. **FX fallback.** EUR instruments trade on Xetra on some Swedish holidays when the Riksbank does not publish. Use the fallback (at most 7 days stale) and log it.
