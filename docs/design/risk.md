# Risk management

Rules are applied to the coordinator's output in this order:

1. **Kill switch:** when active, no order is sent.
2. **System health:** trading stops if yesterday's reconciliation showed a difference, data is incomplete, or the broker connection is down.
3. **Trader drawdown limit:** a trader past its limit is disabled and its portfolio moves to cash.
4. **System drawdown limit:** all traders stop and an alert is raised.
5. **Per-symbol cap:** excess weight is trimmed.
6. **Long only:** any negative weight, or weights summing above 1, are rejected.
7. **Cost filter:** an order whose commission exceeds the threshold is dropped.
8. **Order size cap:** no single order exceeds a set share of total capital (default 50%), as a guard against calculation errors.
9. **Idempotency:** every run has a unique key so no order is sent twice.

Every rejection or adjustment is written to the risk log with its reason.
