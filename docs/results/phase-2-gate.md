# Phase 2 gate review

- **Date:** 2026-11-22
- **Reviewer:** finance-reviewer
- **Commit reviewed:** 285c316
- **Verdict:** PASS

`pytest -q tests/backtest tests/test_strategy_contract.py tests/test_strategies_builtin.py`: 193 passed, 2 skipped. The 2 skips are the DB loader tests in `test_inputs_db.py`, which need `TRADINGBOT_TEST_DATABASE_URL`.

| Criterion | Verdict |
|---|---|
| Engine verified by golden tests and the hand-checked scenario | PASS. `test_costs_golden.py` has the 14 cost cases. `test_metrics.py::test_golden` is an 8-session golden test, recomputed independently by the reviewer. `test_engine_scenario.py` is the 3-month scenario (deferral, dividend, FX fallback, reduced buy, sell), and it matches exactly. |
| No look-ahead | PASS. `MarketSnapshot` drops bars after `as_of` (`engine.py:232`). Sizing uses `fx.view(day)`, which only has fixings up to D (`engine.py:236`, `fx.py:49-56`), and the close of D (`engine.py:354-360`). Fills happen at the next session's raw open with the fill-day fixing (`engine.py:292-296`). `test_engine.py:103` proves a decision cannot see the fill day's fixing. Strategies get no clock, broker or DB. Walk-forward and the sweep pick parameters on train or in-sample data only. |
| Complete cost model | PASS. Commission is a percentage with a minimum and a cap, set per MIC. Slippage is adverse bps added to the fill price. FX conversion is charged on every non-SEK fill with a fee that has a minimum (`costs.py:216-235`). Every fill goes through `fill_costs` (`sim_broker.py:71-80`). The benchmark pays the same costs (`run.py:121-124`). The fee values are still assumptions (see Phase 3 item 5). |
| Profitability not judged | Not judged, as the gate requires. |

## Phase 1 items Phase 2 had to handle

| # | Item | Status and evidence |
|---|---|---|
| 1 | FX timing | Handled. Decisions come after the close of D, once D's fixing has been published, and use only fixings dated D or earlier (`engine.py:236`, `fx.py:49`). Fills use the fill-day fixing (`engine.py:292`). Test: `test_engine.py:103`. |
| 2 | Missing bars | Handled. The last close is carried forward in valuation (`engine.py:213-217`). No order is made when the decision day has no bar (`engine.py:355`). An order whose fill day has no bar is deferred and noted once, never filled at a stale price (`engine.py:280-290`). Tests: `test_engine.py:79`, `:85`, `:130`. |
| 3 | Dividends | Mostly handled. Valuation uses raw prices plus cash dividends derived from adj/raw (`corporate_actions.py:55-82`), credited on the ex-date (`engine.py:176-183`). Missing: a golden test against a real, known dividend. The tests use synthetic data only (Minor 1). |
| 4 | Fills on raw open x FX, signals on adj_close | Handled. Fills: `engine.py:295-296`. Sizing: `engine.py:360`. Signals: `strategies/_common.py` uses `adj_closes`. |
| 5 | Data snapshot recorded | Handled. `inputs.py:87-88` builds a label from the last day, the row counts and a sha256 hash. It is stored on the result (`engine.py:241`) and shown in the report. |
| 6 | Benchmark from 2009-09-25, net of costs, EUR converted with the same FX rule | Partly handled. It is net of costs and goes through the same engine and FX rule (`run.py:110-124`), and the default start is 2011-01-03 (`cli.py:122`). Missing: nothing stops a `--start` before the benchmark's first bar (Minor 2). |
| 7 | Selection bias | Only disclosed. The report notes survivorship bias. But the default strategy universe is every non-benchmark instrument, stocks included (`run.py:98`) (Phase 3 item 2). |
| 8 | FX fallback, at most 7 days stale, logged | Handled for fills (`fx.py:45`, `engine.py:293-294`) and tested in the scenario. Fallbacks during sizing and valuation are not logged (Minor 3). |

## Blocking findings

None.

## Minor findings (deferred)

1. `tests/backtest/test_corporate_actions.py:14`: the dividend golden test uses a synthetic series. Phase 1 item 3 asked for a test against one known dividend. Add a fixture from a stored real series (for example an HM-B or XACT-SVERIGE ex-date) and check the derived amount against the published dividend, within the rounding of adj_close.
2. `run.py:83-87` with `engine.py:355`: if `--start` is before the benchmark's first bar, `once` never buys and the benchmark silently stays in cash, so the comparison is unfair. In `_check_window`, reject a start before the benchmark's first stored bar.
3. `engine.py:357` and `engine.py:369-373`: when sizing or valuation falls back to an older fixing, nothing is logged; only fills log it. Log the fallback, or note it on the result, for these paths too.
4. `sim_broker.py:118-126`: a dividend paid in a foreign currency stays as foreign cash. It is never converted (so no FX fee is charged) and never spent, because buys draw only on SEK. Sizing still counts it in V, so buys get reduced. The effect is negligible today because the EUR ETFs are accumulating. Convert foreign cash to SEK through `fx_conversion` at the next session.
5. `engine.py:255-256`: a dividend or split whose ex-date is a Xetra day but not an XSTO session raises an error instead of rolling to the next session. Credit it on the next XSTO session.
6. `buy_and_hold.py:61` with `engine.py:355`: buy_and_hold `once` never buys an instrument that has no bar on the first session (IS3N from 2014), so that slot stays in cash for the whole run (already deferred at T2.6). Re-check the slot at a later decision, or start at the latest first bar among the instruments.
7. `test_inputs_db.py` has never been run against `tradingbot_test` (2 skips). Run it once and record the result.

## Items Phase 3 must handle

1. Map `FillCosts` and `CashEvent` to immutable double-entry ledger events: SEK plus the original currency at the trade-date fixing, with commission, slippage and FX fee as separate lines. Backtest results go into their own scenario (`backtest.md`: "Results are written to the same ledger").
2. Gate evidence must come from ETF-only universes (`--symbols`). Runs that include stocks are biased upwards and do not count.
3. Fix Minor 2 and Minor 6 before any comparison of a strategy against the benchmark is used as gate evidence.
4. The crisis breakdown cannot cover 2008, because EUNL starts on 2009-09-25 and the default start is 2011. Either state that 2008 is not covered or pick a documented proxy. Do not shorten the period silently.
5. Confirm the IBKR ISK commission, the FX fee and the minimums against the real schedule (open question in risks.md), and rerun with the confirmed values.
6. The risk rules (long-only, limits) must be enforced between the strategy target and the broker. Today only `TargetPortfolio` validation checks them.
7. Check the 2009 SEB-A rights issue (Phase 1 finding 1). Until then, treat SEB-A results from before 2009 as unreliable.
8. Follow up the deferred engine items: the O(n²) rebuild of `fx.view` and the snapshot per decision, Fraction snapping of split ratios, and a dedicated exception subclass for the no-proceeds skip.

## Addendum 2026-11-25 (Minor 7)

`tests/backtest/test_inputs_db.py` was run against `tradingbot_test`: 5 passed, 0 skipped (2026-11-25; 2 before T3.7d added three). The verdict above is unchanged.
