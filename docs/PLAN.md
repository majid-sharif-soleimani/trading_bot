# Automated Trading Bot: Plan

Version: 2 · Date: 2026-11-21

Status and next task: [`PROGRESS.md`](PROGRESS.md).

## Summary

The goal is an automated trading system that is profitable after all costs: commissions, FX conversion, market data, LLM API usage and tax.
It is written in Python, runs on the owner's personal computer, and trades through an ISK account at Interactive Brokers.
Several independent "traders", each with its own strategy and budget, run under one central risk manager.
Every transaction is recorded in a double-entry ledger.
No real money is used until a strategy has passed predefined criteria, first in backtesting and then over several months on a paper account.

**Out of scope (for now):** US markets, short selling, leverage, options, high-frequency trading.

## Decisions

| Topic | Decision |
|---|---|
| Markets | Sweden, Europe and global exposure (via UCITS ETFs domiciled in Europe). US markets excluded. |
| Primary broker | ISK account at IBKR (via IBKR Ireland), using the official API and a paper account. |
| Secondary broker (optional) | A bank ISK without a trading API, via a semi-manual adapter (orders placed by hand). Low priority. |
| Alpaca | Dropped (US markets only). |
| Language | Python |
| Runtime host | Owner's personal computer (systemd scheduler) |
| Trading frequency | Configurable per trader. Default: monthly or weekly. |
| Role of AI | Rule-based traders first. An LLM trader with a small budget later. |
| Order approval | Configurable per account and per trader (auto or manual). |
| Trade types | Long only, no leverage. |
| Market data | Free first (IBKR historical data, public sources), paid later. |
| Reporting and alerts | Local web dashboard |
| Secrets | OS credential store via the `keyring` library |
| Real-money budget | Small; exact amount kept in local config only |
| Ledger base currency | SEK |

## Assumptions (adjustable)

- Max drawdown per trader budget: 20%
- Max drawdown for the whole system: 15%
- Max weight of a single symbol in total capital: 40%
- An order whose commission exceeds 0.5% of its value is not sent. With IBKR's 10 SEK minimum, orders under 2,000 SEK are dropped or batched.
- Initial universe: a few UCITS ETFs (global, Europe, Sweden) and a small number of large caps on Nasdaq Stockholm.
- Benchmark: a global UCITS ETF, buy and hold.

## Phases

The project is built in ten phases. Each phase has its own file with tasks, acceptance criteria and an exit gate.
A phase starts only after the previous phase's gate is passed.
Live status is kept in [`PROGRESS.md`](PROGRESS.md).

| Phase | File | Goal |
|---|---|---|
| 0 | [phase-0-setup.md](phases/phase-0-setup.md) | Repository, tooling, settings, secrets, database |
| 1 | [phase-1-data.md](phases/phase-1-data.md) | Prices, FX rates, calendars and the initial universe |
| 2 | [phase-2-backtest.md](phases/phase-2-backtest.md) | Strategy contract, first strategies, backtest engine, metrics |
| 3 | [phase-3-ledger-risk.md](phases/phase-3-ledger-risk.md) | Ledger, coordinator, risk manager, multiple traders |
| 4 | [phase-4-ibkr.md](phases/phase-4-ibkr.md) | IBKR paper connection, run flow, reconciliation |
| 5 | [phase-5-dashboard.md](phases/phase-5-dashboard.md) | Dashboard, approval queue, alerts, scheduling |
| 6 | [phase-6-paper.md](phases/phase-6-paper.md) | 3 to 6 months of paper trading |
| 7 | [phase-7-live.md](phases/phase-7-live.md) | Real money, small amount, manual approval |
| 8 | [phase-8-llm-trader.md](phases/phase-8-llm-trader.md) | LLM-based trader with a small budget |
| 9 | [phase-9-extensions.md](phases/phase-9-extensions.md) | Optional backlog |

## How progress is tracked

- **Task status** lives in the phase file: each task is a checkbox. `- [ ]` open, `- [~]` in progress, `- [x]` done.
- **Phase status, the current pointer and the work log** live in `PROGRESS.md`.
- **Results** of backtests, paper reviews and gate reviews go to `docs/results/`, one file per review.
- Progress files are updated in the same commit as the code they describe, so the repository is always the truth.

## How to resume (for Claude and for the owner)

Run `/next-task` in Claude Code, or say "continue phase N". The protocol is:

1. Read `docs/PROGRESS.md`: current phase, current task, blockers.
2. Open only the current phase file.
3. Take the task marked `[~]`; if none, the first `[ ]` whose dependencies are done. Mark it `[~]`, regenerate `ROADMAP.md`, commit and push.
4. Read only the design docs listed in that phase's "Read first" line.
5. Write the task card and dispatch `implementer`.
6. Run the automated gate (`ruff`, `mypy`, `pytest`), then the reviewers the task names (`docs/design/roles.md`).
7. On approval: tick the task, add one log line to `PROGRESS.md`, set the next task, regenerate `ROADMAP.md` (`python scripts/roadmap.py`), commit and push.
8. When every task in the phase is done: run the gate review, save it in `docs/results/`, record the verdict in `PROGRESS.md`, and move the pointer to the next phase.
9. Questions and failed gates go to the `decision-maker` subagent, not the owner. If it answers BLOCKED (real money, accounts, legal, irreversible), write it under "Blockers" in `PROGRESS.md` and go on with other work.

Work can stop after any task. Nothing else needs to be remembered between sessions.

## Document map

| File | Content |
|---|---|
| `docs/PLAN.md` | This file: goal, decisions, phases, resume protocol |
| `docs/PROGRESS.md` | Live status and log |
| `docs/ROADMAP.md` | Generated status graph of all phases and tasks |
| `docs/phases/*.md` | Tasks and gates per phase |
| `docs/design/architecture.md` | Layers and data flow |
| `docs/design/contracts.md` | Strategy, trader, broker and data interfaces |
| `docs/design/strategies.md` | Initial traders and strategies |
| `docs/design/risk.md` | Risk rules |
| `docs/design/ledger.md` | Ledger, accounting, reconciliation |
| `docs/design/backtest.md` | Data and backtest engine |
| `docs/design/multi-trader.md` | Multi-trader backtest: capital, funding, postings |
| `docs/design/gate-protocol.md` | Pre-registered Phase 3 gate protocol |
| `docs/design/execution.md` | IBKR, scheduling, run flow |
| `docs/design/dashboard-security.md` | Dashboard, alerts, security |
| `docs/design/evaluation.md` | Metrics, gates, stop conditions |
| `docs/design/structure.md` | Folder layout and libraries |
| `docs/design/roles.md` | Subagent roles and review workflow |
| `docs/design/risks.md` | Project risks and open questions |
| `.claude/agents/*.md` | Subagent definitions |
| `.claude/commands/next-task.md` | The resume command |

---

> This document is not financial or tax advice. Verify broker terms and tax rules with official sources before using real money.
