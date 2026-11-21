# CLAUDE.md

## Plan and progress

- Read `docs/PROGRESS.md` first: it names the current phase and task.
- Work one task at a time from `docs/phases/phase-N-*.md`, following "How to resume" in `docs/PLAN.md` (or run `/next-task`).
- Read only the design docs listed in the phase's "Read first" line.
- Roles and review flow: `docs/design/roles.md`; subagents in `.claude/agents/`.
- Update the task checkbox and `docs/PROGRESS.md` in the same commit as the code.

## Code rules

- Python, `src/` layout, type hints everywhere.
- Money is `Decimal`, never `float`.
- Strategies never touch the broker, database or clock.
- Ledger events are immutable; corrections are reversing entries.
- No secrets, personal data or local paths in code, docs, tests or logs. Secrets come from the OS keyring or a git-ignored local file; commit only templates with fake values.
- Pin dependency versions; add none without a reason.
- Code comments, docs and commit messages in English.

## Commands

- All checks: `scripts/check.sh`
- Tests: `pytest`
- Lint: `ruff check .` and `ruff format --check .`
- Types: `mypy`
