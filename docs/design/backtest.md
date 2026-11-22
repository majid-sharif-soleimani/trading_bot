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

### Guards against self-deception

- Out-of-sample data: build on one period, test on a period never seen.
- Walk-forward testing.
- Parameter sensitivity: for example, 180, 200 and 220-day averages should give similar results.
- Separate review of crisis periods: 2008, 2020, 2022.
- Survivorship bias: free data lacks delisted stocks. This is why the universe starts with ETFs.
