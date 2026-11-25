"""Ledger recording and reconciliation of multi-trader results (pure)."""

from collections import Counter
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from typing import Any

import pytest
from engine_helpers import cost_config
from ledger_helpers import (
    CROSS_FX,
    D0,
    D1,
    D2,
    D3,
    DAYS,
    GOLDEN_FX,
    IDS,
    check_rates,
    entries,
    golden,
    golden_cross,
    shift,
)
from multi_helpers import run, series, trader
from test_multi_engine_random import SEEDS, data, simulate

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.costs import CostConfig
from tradingbot.backtest.multi_ledger import (
    ReconciliationError,
    check_broker_id_length,
    reconcile_run,
    record_run,
)
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.ledger.posting import Posting

AAA, BBB = IDS["AAA"], IDS["BBB"]


def lines(p: Posting) -> list[list[tuple[Any, ...]]]:
    """Per entry: kind, currency, instrument, amount, SEK value, quantity."""
    return [
        [
            (n.account.kind, n.currency, n.account.instrument_id, str(n.amount),
             str(n.amount_sek), None if n.quantity is None else f"{n.quantity:f}")
            for n in e.lines
        ]
        for e in p.entries
    ]  # fmt: skip


def deposit(x: str) -> list[list[tuple[Any, ...]]]:
    return [[("cash", "SEK", None, x, x, None),
             ("allocated_capital", "SEK", None, "-" + x, "-" + x, None)]]  # fmt: skip


def sek(kind: str, amount: str) -> tuple[Any, ...]:
    return (kind, "SEK", None, amount, amount, None)


def eur(kind: str, amount: str, in_sek: str) -> tuple[Any, ...]:
    return (kind, "EUR", None, amount, in_sek, None)


def aaa(amount: str, quantity: str) -> tuple[Any, ...]:
    return ("position", "SEK", AAA, amount, amount, quantity)


def bbb(amount: str, in_sek: str, quantity: str) -> tuple[Any, ...]:
    return ("position", "EUR", BBB, amount, in_sek, quantity)


GOLDEN: dict[str, list[list[tuple[Any, ...]]]] = {
    "r:2024-01-02:SEK:a:deposit": deposit("50000.00"),
    "r:2024-01-02:SEK:b:deposit": deposit("30000.00"),
    "r:2024-01-02:SEK:unallocated:deposit": deposit("20000.01"),
    # 400 * 100 + 20 commission
    "r:2024-01-03:AAA:a:market": [
        [aaa("40000.00", "400"), sek("commissions", "20.00"), sek("cash", "-40020.00")]
    ],
    # 30 * 50 = 1500 EUR + 3 at 10.00; 20 SEK FX fee
    "r:2024-01-03:BBB:b:market": [
        [bbb("1500.00", "15000.00", "30"), eur("commissions", "3.00", "30.00"),
         eur("cash", "-1503.00", "-15030.00")],
        [sek("cash", "-15050.00"), sek("fx_exchange", "15030.00"),
         eur("fx_exchange", "-1503.00", "-15030.00"), eur("cash", "1503.00", "15030.00"),
         sek("fx_costs", "20.00")],
    ],
    # 30 * 0.4505 = 13.515 EUR at 10.50 = 141.96 SEK
    "r:2024-01-04:BBB:b:dividend": [
        [eur("dividends", "-13.52", "-141.96"), eur("cash", "13.52", "141.96")]
    ],
    # a sells 52 of 400 at 110, basis 40 000 * 52 / 400 = 5200
    "r:2024-01-04:AAA:a:market": [
        [aaa("-5200.00", "-52"), sek("cash", "5710.00"), sek("commissions", "10.00"),
         sek("realized_pnl", "-520.00")]
    ],
    # 1 * 50 EUR - 0.50 (1% cap), no P&L; 49.50 * 10.50 = 519.75, less the 20 fee
    "r:2024-01-04:BBB:b:market": [
        [bbb("-50.00", "-525.00", "-1"), eur("cash", "49.50", "519.75"),
         eur("commissions", "0.50", "5.25")],
        [eur("cash", "-49.50", "-519.75"), eur("fx_exchange", "49.50", "519.75"),
         sek("fx_exchange", "-519.75"), sek("cash", "499.75"), sek("fx_costs", "20.00")],
    ],
    # cross of 140 at the open 110; a's basis 34 800 * 140 / 348 = 14 000
    "r:2024-01-04:AAA:b:internal": [[aaa("15400.00", "140"), sek("cash", "-15400.00")]],
    "r:2024-01-04:AAA:a:internal": [
        [aaa("-14000.00", "-140"), sek("cash", "15400.00"), sek("realized_pnl", "-1400.00")]
    ],
    # 208 / 16 = 13 exactly; 140 / 16 = 8.75: 0.75 * 112 * 16 = 1344 in lieu, basis 1320
    "r:2024-01-05:AAA:a:split": [[aaa("-20800.00", "-208"), aaa("20800.00", "13")]],
    "r:2024-01-05:AAA:b:split": [
        [aaa("-15400.00", "-140"), aaa("15400.00", "8.75")],
        [aaa("-1320.00", "-0.75"), sek("cash", "1344.00"), sek("realized_pnl", "-24.00")],
    ],
}  # fmt: skip


# a sells 2 of 20 to b and c at the open 10.01; 10.55 SEK per EUR. Each buyer has N = 10.01 EUR,
# 105.6055 -> 105.61 SEK. S = round2(20.02 * 10.55) = 211.21 splits into 105.61 for b (tie by id)
# and 105.60 for c, whose missing cent is an fx_result gain.
CROSS: dict[str, list[list[tuple[Any, ...]]]] = {
    "r:2024-01-02:SEK:a:deposit": deposit("4000.00"),
    "r:2024-01-02:SEK:b:deposit": deposit("2000.00"),
    "r:2024-01-02:SEK:c:deposit": deposit("2000.00"),
    # 20 * 10 = 200 EUR + 2.00 (1% cap) at 10.00; 20 SEK FX fee
    "r:2024-01-03:BBB:a:market": [
        [bbb("200.00", "2000.00", "20"), eur("commissions", "2.00", "20.00"),
         eur("cash", "-202.00", "-2020.00")],
        [sek("cash", "-2040.00"), sek("fx_exchange", "2020.00"),
         eur("fx_exchange", "-202.00", "-2020.00"), eur("cash", "202.00", "2020.00"),
         sek("fx_costs", "20.00")],
    ],
    "r:2024-01-04:BBB:b:internal": [
        [bbb("10.01", "105.61", "1"), eur("cash", "-10.01", "-105.61")],
        [sek("cash", "-105.61"), sek("fx_exchange", "105.61"),
         eur("fx_exchange", "-10.01", "-105.61"), eur("cash", "10.01", "105.61")],
    ],
    "r:2024-01-04:BBB:c:internal": [
        [bbb("10.01", "105.61", "1"), eur("cash", "-10.01", "-105.61")],
        [sek("cash", "-105.60"), sek("fx_exchange", "105.61"),
         eur("fx_exchange", "-10.01", "-105.61"), eur("cash", "10.01", "105.61"),
         sek("fx_result", "-0.01")],
    ],
    # basis 200 * 2 / 20 = 20.00; P&L 0.02 EUR
    "r:2024-01-04:BBB:a:internal": [
        [bbb("-20.00", "-211.00", "-2"), eur("cash", "20.02", "211.21"),
         eur("realized_pnl", "-0.02", "-0.21")],
        [eur("cash", "-20.02", "-211.21"), eur("fx_exchange", "20.02", "211.21"),
         sek("fx_exchange", "-211.21"), sek("cash", "211.21")],
    ],
    # 18 / 8 = 2.25: 0.25 * 10.03 * 8 = 20.06 EUR in lieu, basis 180 * 0.25 / 2.25 = 20.00.
    # At 10.7302: -214.604 + 215.247812 - 0.643812 round to -214.60 + 215.25 - 0.64 = 0.01.
    "r:2024-01-05:BBB:a:split": [
        [bbb("-180.00", "-1931.44", "-18"), bbb("180.00", "1931.44", "2.25")],
        [bbb("-20.00", "-214.60", "-0.25"), eur("cash", "20.06", "215.25"),
         eur("realized_pnl", "-0.06", "-0.64"), sek("rounding", "-0.01")],
    ],
    # 1 / 8 = 0.125, all in lieu: 0.125 * 10.03 * 8 = 10.03 EUR, basis 10.01
    **{
        f"r:2024-01-05:BBB:{t}:split": [
            [bbb("-10.01", "-107.41", "-1"), bbb("10.01", "107.41", "0.125")],
            [bbb("-10.01", "-107.41", "-0.125"), eur("cash", "10.03", "107.62"),
             eur("realized_pnl", "-0.02", "-0.21")],
        ]
        for t in "bc"
    },
}  # fmt: skip


def check_golden(result: MultiResult, expected: dict[str, list[list[tuple[Any, ...]]]]) -> None:
    postings = record_run(result, IDS)
    assert [p.event.broker_id for p in postings] == list(expected)
    for p in postings:
        assert lines(p) == expected[p.event.broker_id or ""], p.event.broker_id
        (trader_id,) = {n.account.trader_id for e in p.entries for n in e.lines}
        _, day, _, owner, _ = (p.event.broker_id or "").split(":")
        assert trader_id == owner == p.event.payload["trader_id"]
        assert {str(p.event.event_date), *(str(e.entry_date) for e in p.entries)} == {day}
    reconcile_run(result, entries(postings), IDS)


def test_golden_lines() -> None:
    check_golden(golden(), GOLDEN)
    assert check_rates(entries(record_run(golden(), IDS)), GOLDEN_FX)
    assert record_run(golden(), IDS) == record_run(golden(), IDS)


def test_golden_eur_cross_and_split_lines() -> None:
    check_golden(golden_cross(), CROSS)
    assert check_rates(entries(record_run(golden_cross(), IDS)), CROSS_FX)


@pytest.mark.parametrize("seed", SEEDS)
def test_random_runs_reconcile(seed: int) -> None:
    result = simulate(seed)
    drafts = entries(record_run(result, IDS))
    reconcile_run(result, drafts, IDS)
    check_rates(drafts, data(seed)["fx_rates"])


def test_random_runs_cover_the_posting_rules() -> None:
    seen: Counter[str] = Counter()
    for seed in SEEDS:
        for p in record_run(simulate(seed), IDS):
            seen[p.event.event_type] += 1
            seen["cash in lieu"] += p.event.payload.get("cash_in_lieu") is not None
            seen["EUR cross"] += p.event.payload.get("currency") == "EUR" and (
                p.event.broker_id or ""
            ).endswith("internal")
            seen.update(n.account.kind for e in p.entries for n in e.lines)
    for what in ("deposit", "fill", "dividend", "split", "cash in lieu", "EUR cross",
                 "fx_costs", "fx_result", "rounding", "realized_pnl"):  # fmt: skip
        assert seen[what], (what, dict(seen))


def test_one_cent_is_caught_on_its_day() -> None:
    result = golden()
    drafts = entries(record_run(result, IDS))
    i = next(i for i, e in enumerate(drafts) if e.entry_date == D2 and len(e.lines) == 4)
    drafts[i] = shift(drafts[i], 1, 2, "0.01")  # cash +0.01, commissions -0.01: balanced
    with pytest.raises(ReconciliationError) as err:
        reconcile_run(result, drafts, IDS)
    assert str(err.value) == f"r {D2} a cash SEK: ledger 31090.01, book 31090.00"


@pytest.mark.parametrize(
    ("day", "kind", "other", "values"),
    [
        (D2, "commissions", "realized_pnl", "commissions SEK: ledger 10.01, simulator 10.00"),
        (D1, "fx_costs", "fx_exchange", "fx_costs SEK: ledger 20.01, simulator 20.00"),
    ],
)
def test_costs_that_differ_from_the_simulator_are_caught(
    day: date, kind: str, other: str, values: str
) -> None:
    result = golden()
    drafts = entries(record_run(result, IDS))
    for k, e in enumerate(drafts):
        kinds = [(n.account.kind, n.currency) for n in e.lines]
        if e.entry_date == day and {(kind, "SEK"), (other, "SEK")} <= set(kinds):
            i, j = kinds.index((kind, "SEK")), kinds.index((other, "SEK"))
            drafts[k] = shift(e, i, j, "0.01")  # no cash or share changes
            break
    with pytest.raises(ReconciliationError) as err:
        reconcile_run(result, drafts, IDS)
    assert str(err.value) == f"r {day} all traders {values}"


def test_one_share_is_caught_on_its_day() -> None:
    result = golden()
    drafts = entries(record_run(result, IDS))
    i = next(i for i, e in enumerate(drafts) if e.entry_date == D1)
    first, *rest = drafts[i].lines
    drafts[i] = replace(drafts[i], lines=(replace(first, quantity=D(401)), *rest))
    with pytest.raises(ReconciliationError) as err:
        reconcile_run(result, drafts, IDS)
    assert str(err.value) == f"r {D1} a position AAA: ledger 401, book 400"


@pytest.mark.parametrize("broker_id", GOLDEN)
def test_every_missing_posting_is_caught_on_its_day(broker_id: str) -> None:
    result = golden()
    kept = [p for p in record_run(result, IDS) if p.event.broker_id != broker_id]
    _, day, _, owner, _ = broker_id.split(":")
    with pytest.raises(ReconciliationError, match=f"^r {day} {owner} (cash|position) "):
        reconcile_run(result, entries(kept), IDS)


@pytest.mark.parametrize("seed", [4, 12, 18])
def test_a_doubled_random_posting_is_caught_on_its_day(seed: int) -> None:
    result = simulate(seed)
    postings = record_run(result, IDS)
    for p in postings[:: len(postings) // 20]:
        day, owner = p.event.event_date, p.event.payload["trader_id"]
        with pytest.raises(ReconciliationError, match=f"^run{seed} {day} {owner} "):
            reconcile_run(result, entries([*postings, p]), IDS)


def test_books_that_differ_from_the_simulator_are_caught() -> None:
    result = golden()
    drafts = entries(record_run(result, IDS))
    curve = list(result.equity_curve)
    curve[2] = replace(curve[2], cash={**curve[2].cash, "EUR": D("13.53")})
    with pytest.raises(ReconciliationError) as err:
        reconcile_run(replace(result, equity_curve=tuple(curve)), drafts, IDS)
    assert str(err.value) == f"r {D2} all traders cash EUR: ledger 13.52, simulator 13.53"


def test_postings_to_others_or_outside_the_sessions_are_caught() -> None:
    result = golden()
    postings = record_run(result, IDS)
    stray = moved_to(postings[0], "x")
    with pytest.raises(ReconciliationError, match=f"^r {D0} x cash SEK.*50000.00.*has no book"):
        reconcile_run(result, entries([*postings, stray]), IDS)
    (entry,) = postings[0].entries
    late = replace(entry, entry_date=D3.replace(day=6))
    with pytest.raises(ReconciliationError, match=r"^r 2024-01-06 a cash SEK.*not a session"):
        reconcile_run(result, [*entries(postings), late], IDS)


def moved_to(p: Posting, owner: str) -> Posting:
    (entry,) = p.entries
    moved = tuple(replace(n, account=replace(n.account, trader_id=owner)) for n in entry.lines)
    return Posting(p.event, (replace(entry, lines=moved),))


def test_instrument_ids_must_be_complete_and_unique() -> None:
    result = golden()
    with pytest.raises(KeyError):
        record_run(result, {"AAA": 1})
    same = {"AAA": 1, "BBB": 1}
    with pytest.raises(ValueError, match="not unique"):
        reconcile_run(result, entries(record_run(result, same)), same)


def test_two_dividends_on_one_day_get_distinct_ids() -> None:
    days = DAYS[:3]
    ex = [Dividend("CCC", D2, D("1.00")), Dividend("CCC", D2, D("2.00"))]
    result = run(
        [trader("a", {D0: {"CCC": "0.5"}}, "1", ["CCC"])],
        days,
        {"CCC": series(days, ["100", "100", "100"])},
        actions={"CCC": CorporateActions(dividends=tuple(ex))},
    )
    postings = record_run(result, IDS)
    ids = [p.event.broker_id for p in postings if p.event.event_type == "dividend"]
    assert ids == ["r:2024-01-04:CCC:a:dividend", "r:2024-01-04:CCC:a:dividend:2"]
    reconcile_run(result, entries(postings), IDS)


def test_worst_case_broker_id_length() -> None:
    # 64 = run id + ":2024-01-02" (11) + ":AAA" (4) + ":trader_one" (11) + ":dividend:2" (11)
    check_broker_id_length("x" * 27, ["a", "trader_one"], ["AAA", "B"])
    # 64 = run id + ":2024-01-02" (11) + ":SEK" (4) + ":unallocated" (12) + ":deposit" (8)
    check_broker_id_length("x" * 29, ["a"], ["AAA"])
    for run_id, traders, symbols in (
        ("x" * 28, ["a", "trader_one"], ["AAA", "B"]),
        ("x" * 27, ["a", "trader_one"], ["B", "AAAA"]),
        ("x" * 27, ["a", "trader_long"], ["AAA"]),
        ("x" * 30, ["a"], ["AAA"]),
    ):
        with pytest.raises(ValueError, match="at most 64 fit"):
            check_broker_id_length(run_id, traders, symbols)


def test_a_result_without_capital_raises() -> None:
    result = golden()
    equity = {
        t: (replace(p[0], cash={"SEK": D("0.00")}), *p[1:]) for t, p in result.trader_equity.items()
    }
    empty = replace(result, trader_equity=equity, start_unallocated_sek=D("0.00"))
    with pytest.raises(ValueError, match="r: no starting capital"):
        record_run(empty, IDS)


def test_a_result_that_trades_on_the_first_session_raises() -> None:
    result = golden()
    point = replace(result.equity_curve[0], positions={"AAA": D(1)})
    with pytest.raises(ValueError, match="not pre-trade"):
        record_run(replace(result, equity_curve=(point, *result.equity_curve[1:])), IDS)
    early = replace(result.trader_fills[0], session=D0)
    with pytest.raises(ValueError, match="already has events"):
        record_run(replace(result, trader_fills=(early, *result.trader_fills[1:])), IDS)


def test_too_long_or_repeated_broker_ids_raise() -> None:
    result = golden()
    with pytest.raises(ValueError, match="longer than 64"):
        record_run(replace(result, run_id="x" * 40), IDS)
    twice = replace(result, trader_fills=(result.trader_fills[0],) * 2)
    with pytest.raises(ValueError, match="not unique"):
        record_run(replace(twice, cash_events=()), IDS)


@pytest.mark.parametrize(
    ("prices", "plan", "ratio", "message"),
    [  # documented in ledger.md: the engine accepts these, the posting rules do not
        # 1 share becomes 1.001; 0.001 * 4.00 / 1.001 rounds to 0.00
        (["4", "4", "4", "4"], {D0: "0.2"}, "1.001", "cash in lieu is required"),
        # 1 share with basis 0.40 becomes 100; selling 99 removes round2(0.396) = 0.40
        (["0.40", "0.40", "0.004", "0.004"], {D0: "0.02", D2: "0.0002"}, "100",
         "partial removal would leave zero basis on 1 shares"),
    ],
)  # fmt: skip
def test_events_the_posting_rules_reject_raise(
    prices: list[str], plan: dict[date, str], ratio: str, message: str
) -> None:
    free = cost_config().model_dump()
    free["commission"]["XSTO"] |= {"rate": D(0), "minimum": D(0)}
    result = run(
        [trader("a", {d: {"CCC": w} for d, w in plan.items()}, "1", ["CCC"])],
        DAYS,
        {"CCC": series(DAYS, prices)},
        capital="20",
        costs=CostConfig.model_validate(free),
        actions={"CCC": CorporateActions(splits=(Split("CCC", D2, D(ratio)),))},
    )
    with pytest.raises(ValueError, match=message):
        record_run(result, IDS)
