"""Write and read the risk log (`risk_runs` header + `risk_log` rows).

Not pure: lives outside the rule modules. `RiskDecision` already guarantees that details map
str to str. JSONB does not preserve the key order of details; readers must not rely on it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Connection, insert, select

from tradingbot.ledger.tables import SCENARIO_PATTERN
from tradingbot.risk.rules import RiskAction, RiskDecision, RiskRule
from tradingbot.risk.tables import STAGES, RiskLogRow, RiskRunRow


@dataclass(frozen=True)
class RiskRunLog:
    """One logged (scenario, run_key, stage): its day and its decisions in written order."""

    stage: str
    decision_date: date
    decision_count: int
    decisions: tuple[RiskDecision, ...]


def _validate(scenario: str, run_key: str, stage: str) -> None:
    if not re.fullmatch(SCENARIO_PATTERN, scenario, flags=re.DOTALL):
        raise ValueError(f"invalid scenario {scenario!r}: use live, paper or backtest:<run>")
    if not run_key.strip():
        raise ValueError("run_key must not be empty")
    if stage not in STAGES:
        raise ValueError(f"invalid stage {stage!r}: use one of {STAGES}")


def _validate_decision(d: RiskDecision) -> None:
    if not d.reason.strip():
        raise ValueError("risk decision reason must not be empty")
    for name, value in (("trader_id", d.trader_id), ("symbol", d.symbol)):
        if value is not None and not value.strip():
            raise ValueError(f"risk decision {name} must not be empty when given")


def write_risk_decisions(
    conn: Connection,
    *,
    scenario: str,
    run_key: str,
    decision_date: date,
    stage: str,
    decisions: Sequence[RiskDecision],
) -> int:
    """Insert the run header (always, even with no decisions) and the decisions (seq 0..n-1).

    Returns the number of decisions. A second write for the same (scenario, run_key, stage)
    violates the unique constraint; the other stage of a run must use the same decision_date.
    The caller must supply a transaction: header and rows commit together. The cross-stage date
    check is a writer-level guard (read, then insert) that assumes one writer per run; the
    database does not enforce it.
    """
    _validate(scenario, run_key, stage)
    for d in decisions:
        _validate_decision(d)
    other = conn.execute(
        select(RiskRunRow.decision_date).where(
            RiskRunRow.scenario == scenario,
            RiskRunRow.run_key == run_key,
            RiskRunRow.stage != stage,
        )
    ).scalar_one_or_none()
    if other is not None and other != decision_date:
        raise ValueError(f"decision_date {decision_date} differs from the logged run date {other}")
    run_id = conn.execute(
        insert(RiskRunRow)
        .values(
            scenario=scenario,
            run_key=run_key,
            stage=stage,
            decision_date=decision_date,
            decision_count=len(decisions),
        )
        .returning(RiskRunRow.id)
    ).scalar_one()
    if not decisions:
        return 0
    rows = [
        {
            "risk_run_id": run_id,
            "seq": seq,
            "rule": d.rule.value,
            "action": d.action.value,
            "trader_id": d.trader_id,
            "symbol": d.symbol,
            "reason": d.reason,
            "details": dict(d.details),
        }
        for seq, d in enumerate(decisions)
    ]
    conn.execute(insert(RiskLogRow).values(rows))
    return len(rows)


def load_risk_log(
    conn: Connection, *, scenario: str, run_key: str, stage: str
) -> RiskRunLog | None:
    """The logged run, or None when this run and stage were never logged."""
    _validate(scenario, run_key, stage)
    header = conn.execute(
        select(RiskRunRow.id, RiskRunRow.decision_date, RiskRunRow.decision_count).where(
            RiskRunRow.scenario == scenario,
            RiskRunRow.run_key == run_key,
            RiskRunRow.stage == stage,
        )
    ).one_or_none()
    if header is None:
        return None
    rows = conn.execute(
        select(
            RiskLogRow.seq,
            RiskLogRow.rule,
            RiskLogRow.action,
            RiskLogRow.trader_id,
            RiskLogRow.symbol,
            RiskLogRow.reason,
            RiskLogRow.details,
        )
        .where(RiskLogRow.risk_run_id == header.id)
        .order_by(RiskLogRow.seq)
    )
    seqs: list[int] = []
    decisions: list[RiskDecision] = []
    for seq, rule, action, trader, symbol, reason, details in rows:
        seqs.append(seq)
        decisions.append(
            RiskDecision(RiskRule(rule), RiskAction(action), trader, symbol, reason, details)
        )
    if len(decisions) != header.decision_count or seqs != list(range(len(seqs))):
        raise ValueError(
            f"risk log for {scenario}/{run_key}/{stage} is inconsistent: header says "
            f"{header.decision_count} decisions, found seqs {seqs}"
        )
    return RiskRunLog(stage, header.decision_date, header.decision_count, tuple(decisions))
