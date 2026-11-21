# Architecture

The system is built from separate layers. Each layer talks only to the contract of its neighbour.

```mermaid
flowchart LR
    D[Data layer] --> T1[Trader: trend]
    D --> T2[Trader: momentum]
    D --> T3[Trader: LLM - later]
    T1 --> A[Coordinator and budget allocation]
    T2 --> A
    T3 --> A
    A --> R[Risk manager]
    R --> AP{Approval required?}
    AP -- yes --> UI[Dashboard: manual approval]
    UI --> E
    AP -- no --> E[Execution layer]
    E --> B1[IBKR adapter]
    E --> B2[Semi-manual bank adapter]
    E --> SIM[Simulator adapter - backtest]
    B1 --> L[Ledger]
    B2 --> L
    SIM --> L
    L --> REC[Broker reconciliation]
    L --> UI
```

### Layers

1. **Data layer:** fetches historical and daily prices, FX rates and exchange calendars, and stores them in PostgreSQL. Data sources sit behind an interface and are swappable.
2. **Traders:** each trader has a strategy, a universe, a schedule and a budget. Its only output is a target portfolio, never orders.
3. **Coordinator:** converts every trader's target weights into quantities, aggregates them, and nets offsetting orders to reduce cost.
4. **Risk manager:** enforces per-trader and system-wide limits, drops orders that are too expensive, and owns the kill switch.
5. **Execution layer:** turns the difference between current and target holdings into orders and sends them through a broker adapter.
6. **Ledger:** records every event and computes P&L for each trader separately.
7. **Reconciliation:** compares the internal ledger with the broker's records every day.
8. **Dashboard:** reports, charts, alerts and manual order approval.

### Key principle

The same strategy code runs unchanged in backtesting, paper trading and live trading. Only the data adapter and the broker adapter change.
