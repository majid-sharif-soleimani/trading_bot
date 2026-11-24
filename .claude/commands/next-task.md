---
description: Resume the trading bot plan at the next open task (optionally pass a phase number)
---
Resume work on the plan. Argument (optional): phase number to work on: $ARGUMENTS

Follow the protocol in docs/PLAN.md, "How to resume":
1. Read docs/PROGRESS.md. If a phase number was given and its previous gate is not passed, stop and say so.
2. Open only the current (or given) phase file under docs/phases/.
3. Take the task marked [~]; otherwise the first [ ] whose dependencies are done. Mark it [~], run `python scripts/roadmap.py`, then commit and push so the roadmap on GitHub is current.
4. Read only the design docs in that phase's "Read first" line.
5. Write a task card (goal, acceptance criteria, files in scope, relevant contract sections) and dispatch the `implementer` subagent.
6. Run `ruff check`, `mypy` and `pytest`. If they fail, send the failures back to `implementer`; do not call reviewers.
7. Dispatch the reviewers the task names: `finance-reviewer` for F, `eng-reviewer` for E. Pass only the task card, the diff and the relevant docs.
8. Send findings back to `implementer`; after two rejected rounds, ask `decision-maker`.
9. On approval: mark the task [x], add a log line and the next task to docs/PROGRESS.md, run `python scripts/roadmap.py`, then commit and push following CLAUDE.md.
10. If the phase is complete, run the gate review, save it to docs/results/, update the phase status and run `python scripts/roadmap.py`.
Questions: never ask the owner; ask `decision-maker` and record its decision in docs/PROGRESS.md as "decision-maker, owner may override". If it answers BLOCKED, write that under "Blockers" and go on with other work whose dependencies are done.
Keep only verdicts and short summaries in this session. Report at the end in at most 5 lines.
