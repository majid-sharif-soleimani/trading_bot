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

## Implementation

`src/tradingbot/risk/` is pure (no database, broker or clock). Limits live in `config/risk.yaml` (strict Decimal fractions in (0, 1], at most 6 decimal places); the values there are assumptions the owner may change.

- **Risk log.** Migration 0004 adds `risk_runs` (header per scenario, run_key and stage, with decision date and count) and `risk_log` (one row per decision, FK to the header, unique per header and seq); see `risk/tables.py`. Both are immutable (triggers reject UPDATE, DELETE and TRUNCATE). `risk/log.py`, outside the pure rule modules, has `write_risk_decisions` (always writes the header, even with zero decisions, so writing a run and stage twice always fails; the other stage must share the decision date) and `load_risk_log` (needs the stage; returns `None` when never logged). JSONB does not keep the key order of details.
- **Two stages.** `check_targets` runs on trader weights before coordinator sizing (rules 1-6); `check_orders` runs on the coordinator's net orders after netting (rules 1, 2, 4, 6-9). Every rejection, adjustment, halt and alert is returned as a `RiskDecision` (rule, action, trader, symbol, reason with numbers, string details) for the risk log.
- **Halt re-check.** Both stages apply rules 1, 2 and 4, so calling `check_orders` directly cannot bypass them. A halt means no targets, no orders and no attribution this run (`dropped` is empty; the halt decisions explain it). `check_targets` still evaluates rule 3 while halted, so drawdown trips are recorded (`newly_disabled`, DISABLED decisions); rules 6 and 5 are not run then. A halt does not cancel reconciliation of keys already in the sent set; the caller handles that outside the risk check. Each failed health flag is logged separately; a system drawdown logs a halt and an alert (the alert row is what gets notified).
- **Drawdown** is `1 - nav / nav_peak` on a performance index supplied by the caller (time-weighted, capital flows excluded). A limit trips only strictly past the value; exactly at the limit passes. A disabled trader's target is all cash; the caller keeps the disabled state and re-enabling is an owner action.
- **Rule 6 before rule 5 on weights.** Raw weights are checked first (finite Decimals, uppercase symbols as in the config, non-negative, exact sum at most 1), so a calculation error is rejected rather than laundered by trimming. A rejected trader is left out of this run and keeps its holdings. Rule 5 then trims each weight to its cap (per-symbol override, else `max_symbol_weight`); the excess stays cash.
- **Input validation.** `capital_sek` and `run_key` are always validated. After the halt check, every net-order symbol must have a finite price and FX rate > 0, an instrument, a commission rule matching its currency, and FX 1 if it trades in SEK; otherwise `ValueError` (a caller bug, not a risk decision). Zero-net symbols need none of these, since rule 6 uses only holdings and deltas. Missing market data therefore never masks a halt.
- **Rule 6 on orders blocks the symbol.** Every trader order is checked, including symbols fully netted with no market order: a delta that would go short (`delta < -held`), or a net sell above summed holdings, puts the symbol in `blocked_symbols`. A blocked symbol sends no market order and has no internal crossing; the caller leaves its trader orders out of attribution and holdings stay unchanged.
- **Rule 9 next.** Key `{run_key}:{symbol}:{side}`; a key in the set of sent keys goes to `already_sent`, even when the symbol is also blocked by rule 6 (both decisions are logged and `already_sent` takes precedence for reconciliation). It is checked before rules 8 and 7 because an order already on the market must never be treated as unsent: the caller reconciles it with the broker's real fill (attribute with the real executed quantity, or skip if already attributed), never with 0.
- **Rule 8, then rule 7.** Rule 8 rejects (does not trim) an order whose SEK notional `qty x close x fx` exceeds `max_order_share x capital`. Rule 7 applies to BUY orders only, so exits (including a disabled trader moving to cash) are never dropped for cost: cost share = `(round2(commission x fx) + fx_fee) / round2(SEK notional)` from the backtest cost model at the decision-day close and FX; above `max_cost_share`, or a SEK notional that rounds to 0, the buy is dropped. A SELL whose commission reaches the notional (`NoProceedsError` from the cost model) is dropped with an extra ALERT decision.
- **Dropped = not sent, crosses kept.** Orders stopped by rule 7 or 8 are in `dropped` (the decision's action tells a rejection from a drop). They are not sent; the caller passes `Execution` with `executed_quantity` 0 to `attribute`, so internal crosses between traders still happen.
- **Detail keys** (canonical decimal strings, no exponent or trailing zeros; drawdowns and cost shares at 8 dp): rule 2 `flag`; rule 3 `drawdown`, `max_drawdown`; rule 4 the same plus `nav`, `nav_peak`; rule 5 `weight`, `cap`; rule 6 `delta`, `held` (trader) or `net_quantity`, `held_total` (net sell), none for rejected weights; rule 7 `cost_sek`, `notional_sek_rounded`, `cost_share`, `max_cost_share` (or `notional_sek` when it rounds to 0); rule 8 `notional_sek`, `limit_sek`; rule 9 `key`.
