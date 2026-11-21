# Risks and open questions

### Risks

- **Costs versus budget:** with a small budget, the 10 SEK minimum commission per order can eat the profit. Monthly frequency, few symbols and the cost filter are required.
- **Overfitting:** a strategy that only works on the past. The tests in `docs/design/backtest.md` exist for this.
- **Technical faults:** duplicate or wrong orders. Controlled by run idempotency keys, the order size cap, daily reconciliation and manual approval at the start.
- **Host computer unavailable:** tolerable thanks to catch-up runs and low frequency.
- **IB Gateway login:** periodic two-factor login. The bot raises an alert.
- **Free data versus reality:** backtest results may be optimistic.

### Open questions (check after opening the IBKR account)

- Are the API and the paper account fully supported for ISK accounts at IBKR Ireland?
- What does an IBKR market data subscription cost for Nasdaq Stockholm and European exchanges?
- What are the exact IBKR commission and FX conversion fees for an ISK account?
- Which UCITS ETFs make up the final initial universe?
- Does IBKR provide transaction exports (Flex Queries) for automated reconciliation?
