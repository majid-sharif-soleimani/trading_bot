from datetime import date
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tradingbot.risk.log import load_risk_log, write_risk_decisions
from tradingbot.risk.rules import RiskAction, RiskDecision, RiskRule
from tradingbot.risk.tables import RISK_ACTIONS, STAGES

DAY = date(2024, 3, 1)
KW: dict[str, Any] = {"scenario": "paper", "run_key": "r1", "decision_date": DAY}
NO_CONN: Any = None


def _decisions() -> list[RiskDecision]:
    actions, rules = list(RiskAction), list(RiskRule)
    out = [
        RiskDecision(
            rules[i % 9],
            actions[i % 6],
            "t1" if i % 2 else None,
            "AAPL" if i % 3 else None,
            f"reason {i}",
            {"b": "x y", "a": "1", "c": "0.5"},
        )
        for i in range(18)
    ]
    out.append(RiskDecision(RiskRule.IDEMPOTENCY, RiskAction.DROPPED, None, None, "r"))
    return out


def _write(conn: Connection, stage: str, ds: list[RiskDecision], **over: Any) -> int:
    return write_risk_decisions(conn, **{**KW, **over}, stage=stage, decisions=ds)


def test_mirrors_enums() -> None:
    assert set(RISK_ACTIONS) == {a.value for a in RiskAction}
    assert {r.value for r in RiskRule} == set(range(1, 10))
    assert set(STAGES) == {"targets", "orders"}


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"scenario": "prod"}, "scenario"),
        ({"scenario": "live\n"}, "scenario"),
        ({"run_key": " "}, "run_key"),
        ({"stage": "x"}, "stage"),
    ],
)
def test_validation_before_db(over: dict[str, Any], match: str) -> None:
    args: dict[str, Any] = {**KW, "stage": "orders", "decisions": [], **over}
    with pytest.raises(ValueError, match=match):
        write_risk_decisions(NO_CONN, **args)
    args.pop("decision_date")
    with pytest.raises(ValueError, match=match):
        load_risk_log(NO_CONN, **{k: v for k, v in args.items() if k != "decisions"})


@pytest.mark.parametrize(
    "bad",
    [
        RiskDecision(RiskRule.KILL_SWITCH, RiskAction.HALTED, None, None, " "),
        RiskDecision(RiskRule.KILL_SWITCH, RiskAction.HALTED, " ", None, "x"),
        RiskDecision(RiskRule.KILL_SWITCH, RiskAction.HALTED, None, "", "x"),
    ],
)
def test_decision_validation_before_db(bad: RiskDecision) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        write_risk_decisions(NO_CONN, **KW, stage="orders", decisions=[bad])


@pytest.mark.db
def test_round_trip(ledger: Engine) -> None:
    ds = _decisions()
    with ledger.begin() as conn:
        assert _write(conn, "orders", ds) == len(ds)
        assert _write(conn, "targets", ds[:2]) == 2
        run = load_risk_log(conn, scenario="paper", run_key="r1", stage="orders")
        assert run is not None
        assert (run.stage, run.decision_date, run.decision_count) == ("orders", DAY, len(ds))
        assert list(run.decisions) == ds
        tgt = load_risk_log(conn, scenario="paper", run_key="r1", stage="targets")
        assert tgt is not None and list(tgt.decisions) == ds[:2]
        assert load_risk_log(conn, scenario="live", run_key="r1", stage="orders") is None


@pytest.mark.db
def test_empty_run_is_logged(ledger: Engine) -> None:
    with ledger.begin() as conn:
        assert _write(conn, "orders", []) == 0
        run = load_risk_log(conn, scenario="paper", run_key="r1", stage="orders")
        assert run is not None and run.decision_count == 0 and run.decisions == ()
        assert load_risk_log(conn, scenario="paper", run_key="r1", stage="targets") is None


@pytest.mark.db
@pytest.mark.parametrize(("first", "second"), [(1, 1), (0, 1), (1, 0), (0, 0)])
def test_duplicate_run_stage_rejected(ledger: Engine, first: int, second: int) -> None:
    ds = _decisions()
    with ledger.begin() as conn:
        _write(conn, "orders", ds[:first])
    with pytest.raises(IntegrityError), ledger.begin() as conn:
        _write(conn, "orders", ds[:second])


@pytest.mark.db
def test_decision_date_must_match_other_stage(ledger: Engine) -> None:
    with ledger.begin() as conn:
        _write(conn, "targets", [])
        with pytest.raises(ValueError, match="decision_date"):
            _write(conn, "orders", [], decision_date=date(2024, 3, 2))
        _write(conn, "orders", [])


@pytest.mark.db
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE risk_log SET reason = 'x'",
        "DELETE FROM risk_log",
        "TRUNCATE risk_log",
        "UPDATE risk_runs SET decision_count = 5",
        "DELETE FROM risk_runs",
        "TRUNCATE risk_runs CASCADE",
    ],
)
def test_immutable(ledger: Engine, sql: str) -> None:
    with ledger.begin() as conn:
        _write(conn, "orders", _decisions())
    with pytest.raises(DBAPIError, match="append-only"), ledger.begin() as conn:
        conn.execute(text(sql))


_RUN: dict[str, Any] = {"s": "live", "k": "r", "st": "orders", "n": 0}
_ROW: dict[str, Any] = {"rule": 1, "a": "HALTED", "reason": "why", "d": "{}", "sq": 0}
_RUN_SQL = (
    "INSERT INTO risk_runs (scenario, run_key, stage, decision_date, decision_count) "
    "VALUES (:s, :k, :st, '2024-03-01', :n) RETURNING id"
)
_ROW_SQL = (
    "INSERT INTO risk_log (risk_run_id, seq, rule, action, trader_id, symbol, reason, details) "
    "VALUES (:run, :sq, :rule, :a, :t, :sym, :reason, CAST(:d AS jsonb))"
)


@pytest.mark.db
@pytest.mark.parametrize("bad", [{"s": "prod"}, {"k": ""}, {"k": "  "}, {"st": "x"}, {"n": -1}])
def test_db_checks_run(ledger: Engine, bad: dict[str, Any]) -> None:
    with pytest.raises(IntegrityError), ledger.begin() as conn:
        conn.execute(text(_RUN_SQL), {**_RUN, **bad})


@pytest.mark.db
@pytest.mark.parametrize(
    "bad",
    [
        {"rule": 0},
        {"rule": 10},
        {"a": "OK"},
        {"reason": ""},
        {"reason": " "},
        {"d": "[]"},
        {"sq": -1},
        {"t": ""},
        {"sym": ""},
        {"sym": " "},
    ],
)
def test_db_checks_row(ledger: Engine, bad: dict[str, Any]) -> None:
    with pytest.raises(IntegrityError), ledger.begin() as conn:
        run = conn.execute(text(_RUN_SQL), _RUN).scalar_one()
        params = {"run": run, "t": None, "sym": None, **_ROW, **bad}
        conn.execute(text(_ROW_SQL), params)


@pytest.mark.db
def test_db_duplicate_seq_and_missing_run(ledger: Engine) -> None:
    params: dict[str, Any] = {"t": None, "sym": None, **_ROW}
    with pytest.raises(IntegrityError), ledger.begin() as conn:
        run = conn.execute(text(_RUN_SQL), _RUN).scalar_one()
        conn.execute(text(_ROW_SQL), {**params, "run": run})
        conn.execute(text(_ROW_SQL), {**params, "run": run})
    with pytest.raises(IntegrityError), ledger.begin() as conn:
        conn.execute(text(_ROW_SQL), {**params, "run": 999999})


@pytest.mark.db
def test_load_rejects_inconsistent_log(ledger: Engine) -> None:
    with ledger.begin() as conn:
        _write(conn, "orders", _decisions()[:2])
        run = conn.execute(text("SELECT id FROM risk_runs")).scalar_one()
        params: dict[str, Any] = {"run": run, "t": None, "sym": None, **_ROW, "sq": 2}
        conn.execute(text(_ROW_SQL), params)
        with pytest.raises(ValueError, match="inconsistent"):
            load_risk_log(conn, scenario="paper", run_key="r1", stage="orders")
