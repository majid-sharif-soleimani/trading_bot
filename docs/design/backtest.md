# Data and backtesting

### Data

- Adjusted daily prices (dividends and splits)
- Daily FX rates for EUR/SEK and USD/SEK
- Calendars for Nasdaq Stockholm and European exchanges
- Missing bars on a trading day: the engine carries the last value forward and does not trade that instrument that day (see `docs/results/phase-1-data-exceptions.md`).

### Backtest engine

- Event-driven and day-by-day, using the same `Strategy` interface and `SimBroker`.
- Orders fill at the next day's open, not at the same day's close.
- Cost model: IBKR commission (percentage and minimum, configurable), FX conversion, and slippage.
- Results are written to the same ledger, under a separate scenario.

### Engine rules (T2.4: `backtest/engine.py`, `sim_broker.py`, `fx.py`, `corporate_actions.py`)

- Pure and in memory: the caller passes strategy, instruments, bars, FX fixings (SEK per unit), the XSTO session list, dates, schedule, initial SEK cash, `CostConfig`, optional corporate actions and a `data_snapshot` label (stored on the result).
- Schedule: `once | daily | weekly | monthly`. A decision is taken after the close of session D, orders fill at the raw open of the next session. Weekly and monthly decide on the last session of each ISO week or month; every schedule decides on the first session; never on the last. `once` decides only on the first.
- No look-ahead: the strategy gets `MarketSnapshot(as_of=D)`; sizing uses an FX view limited to dates <= D. A fill uses the fixing for the fill day, else the latest earlier one (at most 7 days stale, otherwise an error; a fallback is logged at INFO).
- Sizing: V = positions x raw close x FX + cash x FX at D. Target quantity = floor(weight x V / (close_D x FX_D)). Raw prices only; `adj_close` is for signals.
- Fills: sells before buys, symbols sorted. A buy that exceeds cash is reduced to the largest whole quantity that fits (re-priced via `fill_costs`), or skipped. Cash is never negative in any currency.
- Missing bars: carried forward in valuation, never traded. An order whose fill session has no bar is deferred to the next session with a bar; a new decision cancels all pending orders. No bar on the decision day: the position is kept as is.
- Corporate actions: cash dividends are credited on the ex-date session to holders at the previous close (qty x amount, 0.01 HALF_UP) in the instrument currency. No withholding tax is modelled (ISK; accumulating EU ETFs). Splits scale the quantity before the open; a fractional remainder is cashed out at previous close / ratio. A dividend and a split on the same day: the dividend (per pre-split share) is paid first. `derive_corporate_actions` uses f = adj_close / close; r = f(D-1) / f(D): a split of ratio 1/r if r is near a typical ratio, else a dividend close(D-1) x (1 - r) rounded to 4 dp when r < 1; r > 1 that is not a split raises.
- Pending orders sized in pre-split shares are scaled by the split ratio (floor; a zero-quantity order is dropped with a note), and the carried close is divided by the ratio. Oversells raise; a sell with no proceeds (net SEK after commission and FX fee <= 0) is skipped with a note; a deferral is noted once, orders pending at the end are noted `unfilled_at_end`.
- Known ambiguity: a dividend of about 50 % of the price is indistinguishable from a 2:1 split in the factor and is classified as a split.
- The engine owns pending orders; `SimBroker` owns only state (positions, cash).
- `FillCosts` in the result will need a mapping layer to ledger events in Phase 3.
- `derive_corporate_actions` must be smoke-tested on a real stored series before Phase 2 runs rely on it.
- Result: equity curve (value in SEK at carried-forward closes, cash per currency, positions), fills, cash events, order notes (deferred, cancelled, reduced, skipped), decisions, `data_snapshot`.

### Multi-trader engine (T3.6c: `backtest/multi_engine.py`, `multi_books.py`, `multi_fills.py`, `multi_types.py`, `multi_traders.py`)

- `run_multi_backtest` follows `docs/design/multi-trader.md`; same inputs as `run_backtest` plus `EngineTrader`s (id, strategy, symbols, schedule, constant share), `RiskConfig` and a run id. `engine_trader` builds one from a `TraderConfig` and raises if it is disabled or its share changes within the window. A strategy sees only its trader's symbols and positions.
- Each session: dividends and splits per trader lot, fill the pending orders (`fund`, SimBroker, `attribute`, cent splits), reconcile and value at the close, then risk and decisions for the next open. The last session still runs the target stage (trips are recorded) but plans nothing.
- Every close `check_targets` first runs on all traders with empty weights: this finds rule 3/4 trips without repeating the rules here. If nothing liquidates, it runs again on the real deciders; only that result (or the liquidation) is recorded, then `check_orders` on carried + new orders. Rule 8 may clip a SELL; the rest is sold over the next sessions. Run key `<run>:<day>`.
- A tripped trader (rule 3, or all traders under rule 4) decides every session until flat and its strategy is never asked again. Its pending sell in a symbol without a bar today is carried instead of cancelled, because it cannot be replanned: a missing bar only defers an exit. On the trip day itself everything the trader had pending is cancelled, also a partial sell in a symbol without a bar, so that exit slips one session.
- After a split the re-netted order is sent only if it keeps its side and is at most the approved quantity x ratio; otherwise its market part is dropped (`dropped_after_split`) and the crosses stay. A split of a held symbol whose ratio is not n/d with d dividing 10^8 (e.g. 1:3 reverse) raises.
- Every session raises unless every trader's cash is >= 0, SimBroker filled each funded order in full, and the books plus `unallocated` equal SimBroker's cash and positions exactly.
- Notes carry the requested and the filled quantity per trader. Reasons beyond `run_backtest`: `halt_cancelled` (rule 4 trip), `reduced_counterparty` (a sell cut with its crossing buyer), `no_proceeds_alert`, `dropped_by_risk`, `blocked_by_risk`. `funding` sums each trader's requested and funded buys at the open, without symbols that have no bar, are blocked or are dropped by risk, and without buys a split scales to zero shares; a market part dropped after a split counts as requested but unfunded.
- Parity: one trader, share 1 and limits of 1 give the fills and equity of `run_backtest`, except that rule 7 always drops a buy costing more than its notional (the largest `max_cost_share` is 1) and a sale without proceeds at the decision close.

### Metrics (T2.5: `backtest/metrics.py`)

- Metrics assume no external cash flows (a deposit or withdrawal would count as P&L). A benchmark series must start at its start value on the backtest's first-session date so the windows match.
- Pure, Decimal, one code path for a backtest (`compute_metrics`, start = initial SEK cash) and a benchmark value series (`value_series_metrics`, start = first value).
- Annualisation: 252 periods for Sharpe and Sortino (sample stdev, n-1; Sortino downside deviation divides by all N returns, target = risk-free), 365.25 days for CAGR and turnover years. rf_daily = (1+rf)^(1/252) - 1.
- CAGR, drawdown, recovery (trough back to the previous peak level) and longest drawdown are on daily SEK total value; ratios are `None` when undefined (zero volatility, no drawdown, no losing day, < 2 points).
- Profit factor is day-based (sum of positive over sum of negative daily SEK P&L, including costs, dividends and FX) because trades are rebalances, not round trips.
- Turnover = (traded SEK / 2) / average portfolio value / years, traded SEK = notional x implied FX (sek_equiv / converted_ccy); the initial buy-in is included.
- Costs in SEK = commission + slippage cost (x implied FX) + FX fee, per component rounded 0.01 HALF_UP. Cost share = total costs / (net profit + total costs), `None` if that is <= 0.

### Multi-trader report (T3.6e: `backtest/multi_report.py`)

- `report_run` is pure and uses the metrics code above. System metrics: system equity curve and the real market orders. Trader metrics: the trader's equity curve and its attributed parts; a market and an internal part of one order are two trades. `unallocated` has no metrics.
- An internal part has no costs but counts in turnover at the open like any trade, so the traders' turnover can exceed the system's. The slippage of a market order is split by market shares in cents, like its commission. Traders' SEK costs may differ by cents from the system's, because the FX is implied per part.
- A trader without starting capital has no metrics (`None`). One without trades has zero trades, turnover and costs, and `None` for undefined ratios.
- Per trader also: requested and funded buy notional with the shortfall share (`None` without requests), counts of buys reduced and skipped for cash, count of sells noted `dropped_after_split` (a market part lost, or an order scaled to zero shares), and the rule 3 trip date. Per run: risk decisions per (rule, action), only the pairs that occurred, and the rule 4 trip date.

### Backtest CLI and report (T2.6)

- `tradingbot backtest [--strategy NAME]... [--start] [--end] [--cash] [--schedule] [--symbols] [--params JSON] [--universe] [--costs] [--out]` runs the chosen strategies (default: all three) and the benchmark, then writes one self-contained HTML report (default `reports/backtest.html`) and echoes CAGR, max drawdown and Sharpe per series. Bad input exits non-zero (2 for arguments, 1 for data or run errors).
- `backtest/inputs.py` is the only DB access: all stored history up to `--end` (so strategies warm up before `--start`), SEK FX per instrument currency, XSTO sessions, `derive_corporate_actions` per instrument, and a `data_snapshot` label `<last day>:bars=<n>:fx=<n>:<sha256[:12]>` over the loaded rows. `backtest/run.py` and `backtest/report.py` are pure.
- Defaults: buy_and_hold `once`, trend and momentum `monthly`, strategy parameters as in the strategy params classes (trend window 200; momentum lookback 126, skip 0, top_n 1). The strategy universe is all non-benchmark instruments unless `--symbols` is given. `--params` needs a single strategy; JSON floats parse as Decimal.
- The benchmark is buy_and_hold `once` of the benchmark instrument on the same sessions, cash and cost config, so both curves start on the same date with the same cash.
- The report shows run parameters, a metrics table (strategies plus benchmark, `n/a` for undefined values), SVG equity and drawdown charts, order-note counts by reason and the assumptions (no withholding tax, no external cash flows, benchmark includes costs, survivorship bias). Output is deterministic: no wall-clock timestamp, the cost config is shown by file name only.

### Multi-trader CLI and report (T3.6i: `backtest/multi_run.py`, `multi_html.py`, `cli.py`)

- `tradingbot multi-backtest [--traders] [--risk] [--start] [--end] [--cash] [--universe] [--costs] [--out] [--run-id] [--store]` loads the traders, risk and cost config and the stored inputs (history warms up before `--start`, as for `backtest`). Defaults: `config/traders.yaml`, `config/risk.yaml`, report `reports/multi_backtest.html`. `--cash` must be finite, positive and in whole cents.
- Run id: explicit, or `mb` + 8 hex digits of a SHA-256 over a versioned JSON of the experiment: start, end (as simulated, clamped to the last session), cash in cents, the enabled traders in file order, the risk and cost config values, the benchmark symbol and the data snapshot. It excludes the code version, file names and bytes, comments and disabled traders. After a code change that alters results, pass `--run-id`; `--store` of a distinct experiment with identical inputs also needs an explicit id (the default id is already stored). If the id makes broker ids too long the message says to pass a shorter `--run-id` or shorten trader ids. The monitor run uses the same id, in memory only. Trader id `system` is reserved like `unallocated`.
- Errors: `MultiConfigError` (before any simulation: run id length, no enabled trader, share change inside the window, missing instrument config) and argument or config errors exit 2; data, run (including `ArithmeticError`), reconciliation and store errors exit 1. Database errors print the exception type name only; a `StoreError` adds the cause type name. Only constant shares are supported until T3.6f.
- Two runs: enforced (headline, the only one for the gate) and monitor (the same limits with both drawdown limits 1, labelled diagnostic). Both are recorded, reconciled and P&L-checked in memory, stored or not, and any failure in either exits 1 with no report. A benchmark (buy and hold over the same window, total cash and costs) runs beside them.
- `--store` is opt-in and writes the enforced run only (`store_run`, one top-level transaction); the default writes nothing. Order: instruments and an unused run id are checked first, then the simulation, then the HTML is rendered in memory, then the run is stored, then the file is written; if that write fails after the commit the message says the run was stored.
- The deterministic HTML report shows run id, period, cash, limits of both runs, the basenames of the traders, risk, universe and cost files, the benchmark (symbol, schedule, params), traders with share and starting SEK plus the unallocated row, metrics per trader, system and benchmark, equity and drawdown charts (keyed by label with the kind, so no trader can collide with `system`), trips, funding shortfall, reduced and skipped buys, sells dropped after a split, risk decision counts, the monitor run, the reconciliation result and assumptions (the system row includes idle unallocated cash; the benchmark uses the total initial cash). The console echoes CAGR, max drawdown and Sharpe per row for both runs.

### Robustness tools (T2.7: `backtest/robustness.py`, `robustness_report.py`)

- `tradingbot robustness [--strategy]... [--start] [--end] [--cash] [--split] [--train-years] [--test-years] [--universe] [--costs] [--out]` writes one HTML report (default `reports/robustness.html`) with four sections. Default strategies: trend and momentum; buy_and_hold appears only in the split and crisis sections. Exit codes as for `backtest`.
- Every sub-run starts with fresh initial cash on its window start and warms up on stored history before it. The benchmark runs over exactly the same window, cash and costs.
- Out-of-sample split: default split is the session at index `int(0.7 * n)` of the n sessions in the period. In-sample is the start to the last session before the split, out-of-sample is the split to the end. A split leaving either side empty is an error. Default parameters, strategies and benchmark.
- Parameter sweep: default grids are trend window 150/180/200/220/250 and momentum lookback 63/126/189/252 x top_n 1/2. Each point runs on the in-sample window only; its out-of-sample metrics are shown beside it but never used to choose. A stability line gives min and max in-sample CAGR and Sharpe across the grid.
- Walk-forward: calendar-year folds from the start (train 5 years, test 1 year, step = test length), clipped to sessions. Folds are anchored to `--start`, so a window runs from the start day to the day before the same calendar date (e.g. 3 January to 2 January). A final partial test fold is kept with at least 20 sessions, else dropped. The grid point with the highest train-window Sharpe (undefined ranks lowest, ties go to the first in grid order) runs on the test window; the test window never influences the choice. Chained out-of-sample return = product of (1 + test return) - 1, for strategy and benchmark; positions reset each fold, so buy-in costs are paid every fold. It covers only the test years after the first train block, so it is not comparable with full-period numbers.
- Crisis periods (2008-01-01..2009-03-31, 2020-02-19..2020-04-30, 2022-01-01..2022-12-31): slices of the full-window equity curves, base = value on the last session before the period start, so the first day counts. Total return and max drawdown, strategy and benchmark. A period without a base session or ending after the last session is "not covered" (with the covered range if partial), never truncated.

### Guards against self-deception

- Out-of-sample data: build on one period, test on a period never seen.
- Walk-forward testing.
- Parameter sensitivity: for example, 180, 200 and 220-day averages should give similar results.
- Separate review of crisis periods: 2008, 2020, 2022.
- Survivorship bias: free data lacks delisted stocks. This is why the universe starts with ETFs.
