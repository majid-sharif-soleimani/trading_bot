# Evaluation criteria

### Metrics (per trader and system-wide)

- Net annual return (CAGR), after all costs
- Comparison with the benchmark
- Max drawdown and recovery time
- Sharpe, Sortino and Calmar ratios
- Profit factor
- Portfolio turnover and costs as a share of gross profit
- Number of trades

### Backtest gate (required before paper trading)

- Net return close to or above the benchmark
- Max drawdown clearly below the benchmark's
- Sharpe ratio better than the benchmark's
- Stable under parameter sensitivity and on out-of-sample data

### Paper gate (required before real money)

- At least 3 to 6 months of runs without technical errors
- Behaviour close to the backtest
- No unresolved reconciliation differences

### Stop conditions

- Trader: past its drawdown limit, or trailing the benchmark for several consecutive months.
- System: past the system drawdown limit, or any serious technical fault (duplicate order, missing data, reconciliation difference).
