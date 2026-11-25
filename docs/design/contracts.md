# Contracts (interfaces)

All are defined with `typing.Protocol` and `pydantic` models.

### Strategy

```python
class Strategy(Protocol):
    name: str
    version: str

    def target_weights(
        self,
        as_of: date,
        market: MarketSnapshot,       # prices and indicators available up to as_of
        positions: PositionsView,     # this trader's current positions
    ) -> TargetPortfolio: ...
```

- `TargetPortfolio` maps symbol to weight (between 0 and 1). The remainder is cash.
- A strategy has no access to the broker, the database or the system clock. It sees only the data it is given. This prevents look-ahead bias in backtests.

### Trader

```python
class TraderConfig(BaseModel):
    id: str
    strategy: str                 # registered strategy name
    params: dict                  # strategy parameters
    universe: list[str]           # symbols
    schedule: Literal["daily", "weekly", "monthly"]
    budget_share: Decimal | None  # share of total capital, e.g. 0.4, for all time
    allocations: list[Allocation] | None  # [{from: date, budget_share: Decimal}], alternative
    approval: Literal["auto", "manual"]
    account: str                  # which broker account
    enabled: bool
```

Trader settings live in `config/traders.yaml` and are validated at load by `traders/config.py` (`load_traders(path, known_symbols=None)`); any problem raises `TraderConfigError` naming the file, the trader and the field.

- An empty file or `traders:` with no value is rejected; write `traders: []` for no traders.
- Give exactly one of `budget_share` or `allocations`. Allocations have strictly ascending, unique `from` dates; a share is in [0, 1] with at most 6 decimal places (0 = paused from that date). `budget_share_on(trader, day)` returns the latest allocation with `from <= day`, 0 before the first one.
- Sum rule: the shares of enabled traders must total at most 1 on every date where an enabled trader's allocation changes, and for all-time shares.
- `day` is the decision date. A share is applied once, at the close of the first session it is in force: the trader is then entitled to the share times total capital (all NAVs plus `unallocated`). After that it sizes with its own NAV, less what it still owes after a cut; it is not rebalanced to the share until the share changes again. Fills are at the next open. A share of 0 means the trader's target is all cash (its holdings are sold, replanned every session until flat), not frozen. Rules: `multi-trader.md`, Share changes. `TradersFile.traders_on(day)` returns all enabled traders with their share, including 0, in file order. Disabled traders are not run at all, so give a trader that holds positions a share-0 allocation before disabling it.
- `TradersFile.active_on(day)` returns `(trader, share)` for enabled traders with share > 0, in file order.
- `id` matches `^[a-z0-9][a-z0-9_-]{0,31}$` (it is the ledger `trader_id`). The strategy must be registered and `params` must validate. The universe is non-empty with unique uppercase symbols; with `known_symbols` every symbol must be in it.
- No database tables yet: `traders` and `allocations` tables come when the live run needs them.

### Coordinator

`coordinator/{plan,clipping,funding,attribution,splits}.py` are pure (no database, broker or clock).

- `plan_orders(traders, prices, fx)`: per trader and symbol `want = floor(w x budget_sek / (close x fx))` (28 digits), `delta = want - held`; a held symbol without a target weight has w = 0. `prices` are raw closes on the decision day; `fx` is SEK per unit keyed by symbol (SEK = 1). `prices` and `fx` must be the decision-day (close of D) values; fill-day values go only into `Execution`. A symbol without a price keeps its quantity and is reported in `Plan.skipped` (a symbol with zero weight and zero holding is not reported). Holdings must be whole shares, trader ids unique, budgets >= 0.
- Deltas are netted per symbol into one `NetOrder` (quantity = |buys - sells|, none if they cancel); `crossed` = min(buys, sells). Net orders list sells before buys, symbols sorted. `net_orders(trader_orders, skipped)` does this netting alone (one order per trader and symbol, whole nonzero deltas) and is reused for carried orders and the funded plan.
- `hold_back(plan, clipped) -> (today, held)` splits the trader orders when rule 8 clips net sells (`clipped`: symbol -> approved shares, at most the net sell). Each clipped symbol's sellers get today's part by largest remainder of crossed + clipped, so today's orders net to the clipped quantity; `held` is the rest of their deltas (sells only). Zero deltas are left out; today + held = plan per trader and symbol. The caller merges `held` per trader and symbol into the next plan unless the trader decides again.
- `fund(trader_orders, approved, dropped, blocked, no_bar, opens, fx, instruments, cash_sek, cost_config) -> Funding` reduces orders at the fill open to what each trader's SEK cash pays (rules: `multi-trader.md`, Funding). Every net order needs exactly one of approved (with the full net quantity; for a clipped sell pass today's orders from `hold_back`), dropped, blocked; already-sent orders (rule 9) must be reconciled by the caller, not passed to `fund`. Returns the effective `plan` (execute its net orders, sells first, attribute with E = net), `dropped` and `no_proceeds` symbols (E = 0; `no_proceeds` = the net sale, or some seller's part of it, yields no SEK), signed `reductions`, and `deferred` (untouched no-bar orders; dropped or blocked ones are not carried). It raises if an order grows or flips, a sale exceeds the plan, or the market order exceeds the approved quantity.
- `attribute(plan, executions)`: one `Execution` per symbol with trader orders (reference price = raw open at the fill session; executed quantity E between 0 and the net quantity; fill price, commission and FX fee of that one order). The small side trades fully and internally at the reference price with no costs. The large side receives crossed + E shares pro rata to its deltas, of which `crossed` is internal (pro rata again) and the rest is market. Commission and FX fee are split in cents pro rata to market shares. Every split uses largest remainder on integers, ties by trader id ascending, so all parts sum exactly. Internal buys = internal sells = crossed, and market quantities sum to E.
- `split_market(side, quantities, notional, commission, sek_equiv, fx_fee_sek, currency)` and `split_internal(buyers, sellers, open_price, fx_rate_sek, currency)` return cent-exact `TraderPart`s (N_i, K_i, C_i, S_i, F_i or None) for `post_fill` and `Conversion` (rules: `multi-trader.md`, Postings). They raise `NoAmountError` (a `ValueError`) if a part has no notional, net or SEK amount.

### Broker

```python
class Broker(Protocol):
    def account_summary(self) -> AccountSummary: ...
    def positions(self) -> list[Position]: ...
    def place_order(self, order: OrderRequest) -> OrderAck: ...
    def cancel_order(self, broker_order_id: str) -> None: ...
    def fills_since(self, since: datetime) -> list[Fill]: ...
    def cash_activity_since(self, since: datetime) -> list[CashEvent]: ...
```

Implementations:
- `IbkrBroker`: IBKR paper and live accounts
- `SimBroker`: backtest simulator with a cost model (below)
- `ManualBroker`: for a bank without a trading API. Shows orders in the dashboard and takes fills from the user or from an imported transaction file.

**Cost model** (`backtest/costs.py`, config `config/costs.yaml` loaded by `load_cost_config`; default values are assumptions to confirm against IBKR's ISK schedule). `fill_costs(side, quantity, ref_price, mic, currency, fx_rate_sek, cfg) -> FillCosts` is pure. Fill price = ref·(1 ± bps/10000) (+ for BUY), not rounded; bps per MIC, else the default. N = round2(qty·fill). Commission = round2(min(max(rate·N, minimum), max_rate·N)) in the trade currency per MIC; the cap overrides the minimum. For a non-SEK trade, N ± commission is converted at `fx_rate_sek` (SEK per unit): sek_equiv = round2(amount·fx), FX fee = round2(max(fx_rate·sek_equiv, minimum_sek)) in SEK, and net trade-currency cash is 0.00. A SEK trade needs fx = 1 and pays no FX fee. Quantities must be positive integers; the trade currency must match the MIC's rule currency; an optional `default_commission` rule covers MICs without their own rule (same currency check). A SELL (SEK or foreign) whose net SEK after commission and FX fee is <= 0 raises `NoProceedsError`. round2 is 0.01 ROUND_HALF_UP, once per component; costs are magnitudes, net cash is signed (outflow < 0); slippage is embedded in the fill price and reported only for information. FX date rule: a fill at the open of D uses the fixing for D; decisions after the close of D use fixings on or before D (so a fill at the open of F uses F's fixing, not the decision's). Enforced by `backtest/engine.py` (T2.4; rules in `docs/design/backtest.md`). Not modelled yet: tiered exchange and clearing fees, UK stamp duty, French FTT.

### Market data

```python
class MarketData(Protocol):
    def daily_bars(self, symbol: str, start: date, end: date) -> list[Bar]: ...  # inclusive, ascending, raw OHLC + adj_close, Decimal
    def fx_rate(self, base: str, quote: str, on: date) -> Decimal: ...
    def trading_days(self, exchange: str, start: date, end: date) -> list[date]: ...
```

`PriceSource` (`data/sources.py`) is the daily-bars part of `MarketData`; `trading_days` is in `data/calendars.py` (T1.4).

`FxSource` (`data/sources.py`, `daily_rates(base, quote, start, end) -> list[FxRate]`) is the fx part. Source: Sveriges Riksbank SWEA daily SEK fixings (EUR/SEK, USD/SEK), stored in `fx_rates` by `data/fx_store.py`. `fx_rate(session, base, quote, on)` returns the rate for `on` or the latest published before it (weekends, holidays), never a later one; it raises if none exists within 7 days, returns 1 for base == quote, and uses 1/rate (10 decimals) if only the inverse pair is stored.

Calendars (`data/calendars.py`, wraps `exchange_calendars`, keyed by MIC: XSTO, XETR, XLON, XAMS, XPAR, XSWX): `trading_days(exchange, start, end) -> list[date]` (inclusive, ascending), `is_trading_day`, `previous_trading_day`/`next_trading_day` (strictly before/after), `session_open`/`session_close(exchange, day) -> datetime` (timezone-aware UTC, reflects early closes). An unknown MIC, start > end, a date outside the library's calendar bounds, or a session query on a non-trading day raises `CalendarError`; nothing is silently truncated.

`adj_close` levels depend on the fetch date: a new dividend or split rescales the whole history. Storage must therefore refetch the full history, or derive adjustment factors from raw close plus corporate actions.

Sync (`data/sync.py`, CLI `tradingbot data sync`): the universe comes from a YAML file (`data/universe.py`; `source_symbol` is the Yahoo ticker and lives in config only). Instruments are upserted by ISIN. Prices refetch full history per instrument; values are quantized to the column scale and rows are upserted on (instrument_id, date), updating only rows that differ, so an identical re-run writes 0 rows and revised history (e.g. a new dividend) is counted as `revised`. FX is incremental (latest stored date minus 10 days, to today). Each instrument and pair commits separately; a `DataSourceError` is recorded in the summary and the run continues, and the CLI exits non-zero if anything failed.

Quality (`data/quality.py`, CLI `tradingbot data quality`, also run at the end of sync): reads the database only and writes a Markdown report (default `reports/data-quality.md`). Checks: missing trading days, bars on non-trading days, invalid bars, adj_close jumps above a threshold (default 25%), raw-close jumps not followed by adj_close (possible split), stale last bar, FX gaps over 7 days. `--strict` makes findings a non-zero exit.
