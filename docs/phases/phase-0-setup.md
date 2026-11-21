# Phase 0 — Setup

**Goal:** a clean, reproducible project skeleton with tooling, settings, secrets handling and a database.
**Requires:** nothing.
**Read first:** `docs/design/structure.md`, `docs/design/dashboard-security.md` (security part), `CLAUDE.md`.

Legend: review `E` = eng-reviewer, `F` = finance-reviewer. Model `S` = Sonnet, `O` = Opus. Status: `[ ]` open, `[~]` in progress, `[x]` done.

## Tasks

- [x] **T0.1 Planning docs in the repo** — add `docs/`, `.claude/agents/`, `.claude/commands/`; add a short "Plan and progress" pointer to `CLAUDE.md`. Done when: files committed, links resolve. Review: E · Model: S
- [ ] **T0.2 Project skeleton** — `pyproject.toml` with pinned versions, `src/tradingbot/` layout from `structure.md`, `.gitignore`, README. Done when: `pip install -e .` works and an empty `pytest` passes. Review: E · Model: S
- [ ] **T0.3 Quality tooling** — `ruff`, `mypy` (strict for `domain/`, `ledger/`, `risk/`), `pytest` config, one `check` command, GitHub Actions running all three. Done when: CI is green on main. Review: E · Model: S
- [ ] **T0.4 Settings and secrets** — `pydantic-settings`, `config/settings.yaml`, `config/traders.yaml` schema stub, `keyring` helper, `.env.example` with fake values. Done when: settings load and validate in a test; no secret in the repo. Review: E · Model: S
- [ ] **T0.5 Database** — PostgreSQL via Docker Compose, SQLAlchemy base, Alembic with a first empty migration, a test database fixture. Done when: `alembic upgrade head` and DB tests pass locally and in CI. Review: E · Model: S

## Gate

- All checks green locally and in CI.
- `git log -p` contains no secret, personal data or local path.
- `eng-reviewer` approves the skeleton as a whole.
