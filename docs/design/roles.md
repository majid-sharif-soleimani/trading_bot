# Roles and review workflow

Four roles build the system, each run as a separate Claude Code subagent with its own instructions (`.claude/agents/`).
The main session acts as orchestrator: it splits work into tasks, dispatches subagents, and keeps only their short reports.
A reviewer never shares context with the implementer, so the work is not grading itself.

### Roles

| Role | Subagent | Responsibility | Tools | Model |
|---|---|---|---|---|
| Implementer | `implementer` | Writes code and tests for one task | Read, Edit, Write, Bash | Sonnet by default; Opus for ledger, risk and execution |
| Financial reviewer | `finance-reviewer` | Checks the change against market, financial and accounting logic | Read, Grep, Glob, Bash (read-only use) | Opus |
| Senior software engineer | `eng-reviewer` | Checks simplicity, maintainability, debuggability and extensibility | Read, Grep, Glob, Bash (read-only use) | Sonnet |
| Decision maker | `decision-maker` | Answers open questions in the owner's place; escalates money, accounts, risk limits, failed gates and scope | Read, Grep, Glob, Bash, WebSearch, WebFetch (read-only use) | Opus |

### Workflow per task

1. Orchestrator writes a task card: goal, acceptance criteria, files in scope, relevant contract sections.
2. `implementer` delivers a small diff with tests and a 5-line summary.
3. Automated gate runs first: `ruff`, `mypy`, `pytest`. A failing gate goes straight back to the implementer; no reviewer is called.
4. `finance-reviewer` runs only if the diff touches finance-relevant modules (below).
5. `eng-reviewer` runs on every diff.
6. Each reviewer returns `APPROVE` or `CHANGES_REQUESTED` with findings.
7. Findings go back to the implementer. After two rejected rounds the task goes to `decision-maker`, which may escalate to the owner.
8. On approval of both, the change is merged.

**Finance-relevant modules:** `strategies/`, `backtest/`, `coordinator/`, `risk/`, `execution/`, `brokers/`, `ledger/`, `metrics/`, and any data adjustment (dividends, splits, FX, calendars).

In phases 3, 4 and 7 both reviews are mandatory on every task, and phase gates (`docs/phases/`) get a full review by `finance-reviewer` on Opus, optionally Fable.

### Token efficiency without losing quality

- **Small tasks:** a task targets a diff of roughly 300 lines or less. Small diffs are cheaper to review and reviewed better.
- **Narrow context:** a reviewer receives the task card, the diff and the relevant contract sections, not the whole repository. It reads more files only when a finding requires it.
- **Split documentation:** the plan is split into `docs/PLAN.md`, `docs/PROGRESS.md`, one file per phase under `docs/phases/` and one file per topic under `docs/design/`, so each agent loads only what its task needs. `CLAUDE.md` stays short: conventions, commands and pointers to those files.
- **Machines before models:** linting, type checks and tests run before any reviewer. A reviewer never spends tokens on what a tool can catch.
- **Golden tests:** `finance-reviewer` defines hand-checked fixtures once (ledger entries for a trade with FX, cost model edge cases, a metrics example with known results). Regressions are then caught by `pytest` instead of repeated review.
- **Structured, capped output:** reviewers return a verdict and at most 10 findings, ordered by severity, each with `file:line`, the problem and a suggested fix. No restating the diff, no praise.
- **Right model per job:** Opus where an error costs money (financial review, ledger, risk, execution); Sonnet for routine implementation and engineering review.
- **Lean orchestrator:** the main session keeps verdicts and summaries only, never full diffs or file dumps.
