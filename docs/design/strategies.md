# Initial traders and strategies

| Trader | Strategy | Default schedule | Description |
|---|---|---|---|
| Trend | Long-term moving average | Monthly | Hold while price is above the 200-day moving average, otherwise cash. Applied to a few ETFs. |
| Momentum | Relative momentum | Monthly | Each month, buy the N assets with the highest 6 to 12 month return. |
| Benchmark | Buy and hold | — | Comparison only. Places no real trades. |
| LLM (later phase) | LLM decision with structured output | Monthly | Output is the same `TargetPortfolio` and passes through the same risk manager. Small budget. |

Candidates for later research: dual momentum, fixed allocation with periodic rebalancing, breakout.
