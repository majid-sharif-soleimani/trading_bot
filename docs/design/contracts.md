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
    budget_share: Decimal         # share of total capital, e.g. 0.4
    approval: Literal["auto", "manual"]
    account: str                  # which broker account
    enabled: bool
```

Trader settings live in a YAML file and are validated at startup.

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
- `SimBroker`: backtest simulator with a cost model
- `ManualBroker`: for a bank without a trading API. Shows orders in the dashboard and takes fills from the user or from an imported transaction file.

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
