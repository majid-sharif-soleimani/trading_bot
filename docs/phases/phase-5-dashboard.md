# Phase 5 — Dashboard and scheduling

**Goal:** the bot runs on schedule and the owner can follow, approve and stop it from a local dashboard.
**Requires:** Phase 4 gate.
**Read first:** `docs/design/dashboard-security.md`, `docs/design/execution.md` (Scheduling).

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

## Tasks

- [ ] **T5.1 Dashboard skeleton** — FastAPI on localhost, overview and per-trader pages with charts. Done when: pages render from real paper data. Review: E · Model: S
- [ ] **T5.2 Approval queue** — manual orders wait for approval; approve or reject from the dashboard. Done when: an approved order is sent, a rejected one is logged. Review: F+E · Model: S
- [ ] **T5.3 Operations pages** — ledger, reconciliation, risk log, runs and errors. Done when: each page shows the latest data. Review: E · Model: S
- [ ] **T5.4 Alerts and kill switch** — alerts from `dashboard-security.md`; kill switch blocks all orders. Done when: each alert and the kill switch are tested. Review: F+E · Model: S
- [ ] **T5.5 Scheduling and backups** — systemd service and timer with `Persistent=true`, runbook, database backup script. Done when: a missed run is caught up after the computer wakes. Review: E · Model: S

## Gate

- Two weeks of scheduled runs on paper with no manual action except approvals.
- Result saved to `docs/results/phase-5-gate.md`.
