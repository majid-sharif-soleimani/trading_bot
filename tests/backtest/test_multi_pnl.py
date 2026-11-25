"""P&L decomposition and the Q8 identity of posted multi-trader runs (pure)."""

import copy
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Context, localcontext
from decimal import Decimal as D

import pytest
from engine_helpers import fx_series
from ledger_helpers import (
    D0,
    D1,
    D2,
    D3,
    DAYS,
    GOLDEN_MARKET,
    IDS,
    entries,
    golden,
    market_of,
    shift,
)
from multi_helpers import run, series, trader
from test_multi_engine_random import SEEDS, data, simulate

from tradingbot.backtest.corporate_actions import CorporateActions, Dividend, Split
from tradingbot.backtest.multi_ledger import record_run
from tradingbot.backtest.multi_pnl import DayPnl, MarketData, PnlError, decompose_run
from tradingbot.backtest.multi_types import MultiResult
from tradingbot.domain.market import FxRate
from tradingbot.ledger.posting import EntryDraft, LineDraft, round2

# 10 EUR shares bought at 50, a dividend, a price and an FX gain, all sold at 60.
MARKET = MarketData(
    {"BBB": series(DAYS, ["50", "50", "55", "60"])},
    [*fx_series([D0, D1], "10"), *fx_series([D2], "10.5"), *fx_series([D3], "11")],
    {"BBB": CorporateActions(dividends=(Dividend("BBB", D2, D("0.4")),))},
)


def round_trip() -> MultiResult:
    return run(
        [trader("a", {D0: {"BBB": "0.5"}, D1: {"BBB": "0.51"}, D2: {}}, "1", ["BBB"])],
        DAYS,
        MARKET.bars,
        capital="10000",
        fx=MARKET.fx_rates,
        actions=MARKET.corporate_actions,
    )


def decompose(
    result: MultiResult, market: MarketData, drafts: list[EntryDraft] | None = None
) -> tuple[DayPnl, ...]:
    drafts = entries(record_run(result, IDS)) if drafts is None else drafts
    return decompose_run(result, drafts, IDS, market)


# day: cash, positions, commissions, fx_costs, dividends, realized_pnl, fx revaluation, unrealised
ROUND_TRIP: dict[date, tuple[str, ...]] = {
    D0: ("10000", "0", "0", "0", "0", "0", "0", "0"),
    # buy 500 EUR + 3 at 10.00; fee 20
    D1: ("4950", "5000", "-30", "-20", "0", "0", "0", "0"),
    # dividend 4 EUR at 10.50; 500 EUR of cost gains 0.50 SEK each; 50 EUR price gain at 10.50
    D2: ("4992", "5775", "-30", "-20", "42", "0", "250", "525"),
    # sell at 600 - 3 EUR at 11: 4950 + 6567 - 20, and 4 EUR of dividend are worth 44;
    # realised 100 EUR at 11. The closed position was booked at 5000 and removed at 5500 SEK:
    # its residual of -500 is an FX gain of 500, plus 44 - 42 on the EUR cash.
    D3: ("11541", "0", "-63", "-40", "42", "1100", "502", "0"),
}


def test_round_trip_golden() -> None:
    rows = decompose(round_trip(), MARKET)
    assert [(r.session, r.trader_id) for r in rows] == [
        (d, t) for d in DAYS for t in ("a", "unallocated", None)
    ]
    kinds = ("commissions", "fx_costs", "dividends", "realized_pnl")
    for r in rows:
        if r.trader_id == "unallocated":
            assert (r.nav, r.net_capital, dict(r.booked)) == (0, 0, {})
            continue
        cash, positions, *pnl = (D(x) for x in ROUND_TRIP[r.session])
        assert (r.cash, r.positions, r.nav) == (cash, positions, cash + positions)
        assert [*(r.booked.get(k, 0) for k in kinds), r.fx_revaluation, r.unrealised] == pnl
        assert not any(v for k, v in r.booked.items() if k not in kinds)
        assert r.net_capital == 10000
        assert r.nav - r.net_capital == sum(pnl)


def test_snapshot_values_are_rounded_to_cents() -> None:
    row = decompose(round_trip(), MARKET)[0]
    row = replace(row, nav=D("3.005"), cash=D("1.0049"), positions=D("2.0001"))
    assert row.snapshot() == {
        "snapshot_date": D0,
        "trader_id": "a",
        "nav_sek": D("3.01"),
        "cash_sek": D("1.00"),
        "positions_sek": D("2.00"),
        "net_capital_sek": D("10000.00"),
    }


@pytest.mark.parametrize("seed", SEEDS)
def test_random_runs_hold_the_identity_every_session(seed: int) -> None:
    result = simulate(seed)
    rows = decompose(result, market_of(data(seed)))  # compares every NAV with the engine's
    assert len(rows) == len(result.equity_curve) * (len(result.trader_equity) + 2)
    with localcontext(Context(prec=100)):
        for r in rows:
            assert r.nav == r.cash + r.positions
            explained = sum(r.booked.values(), r.fx_revaluation + r.unrealised)
            assert r.nav - r.net_capital == explained
    # the booked kinds against the engine's own events
    for tid in result.trader_equity:
        last = next(r for r in rows[::-1] if r.trader_id == tid)
        parts = [f for f in result.trader_fills if f.part.trader_id == tid]
        assert last.booked.get("commissions", 0) == -sum(
            round2(f.part.commission * f.fx_rate_sek) for f in parts
        )
        assert last.booked.get("fx_costs", 0) == -sum(f.part.fx_fee_sek or 0 for f in parts)


# --- mutants


def without_realized(e: EntryDraft) -> EntryDraft:
    """The entry without its P&L line: unbalanced, so the draft checks must be bypassed."""
    out = copy.copy(e)
    kept = tuple(n for n in e.lines if n.account.kind != "realized_pnl")
    object.__setattr__(out, "lines", kept)
    return out


def at_proceeds(e: EntryDraft) -> EntryDraft:
    """Balanced: the sale removes its proceeds from the basis instead of booking a P&L."""
    out = [replace(n, amount=D(-600), amount_sek=D(-6600)) if n.quantity else n for n in e.lines]
    return replace(e, lines=tuple(n for n in out if n.account.kind != "realized_pnl"))


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (without_realized, rf"^r {D3} a: NAV - net capital 1541.*, explained P&L 441"),
        (at_proceeds, rf"^r {D3} a instrument 12: -600 for -10 shares is not the average cost"),
    ],
)
def test_missing_realized_pnl_is_caught(
    mutate: Callable[[EntryDraft], EntryDraft], message: str
) -> None:
    result = round_trip()
    drafts = [
        mutate(e) if any(n.account.kind == "realized_pnl" for n in e.lines) else e
        for e in entries(record_run(result, IDS))
    ]
    with pytest.raises(PnlError, match=message):
        decompose(result, MARKET, drafts)


def relabel(drafts: list[EntryDraft], old: str, new: str) -> list[EntryDraft]:
    def move(n: LineDraft) -> LineDraft:
        kind = new if n.account.kind == old else n.account.kind
        return replace(n, account=replace(n.account, kind=kind))

    return [replace(e, lines=tuple(move(n) for n in e.lines)) for e in drafts]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("realized_pnl", "allocated_capital", f"{D3} a: net capital 11100.00, engine 10000.00"),
        ("dividends", "allocated_capital", f"{D2} a: net capital 10042.00, engine 10000.00"),
        ("allocated_capital", "realized_pnl", f"{D0} a: net capital 0, engine 10000.00"),
        ("dividends", "realized_pnl", f"{D2} a: dividends 0, engine 42.00"),
        ("realized_pnl", "dividends", f"{D3} a: dividends 1142.00, engine 42.00"),
    ],
)
def test_balanced_lines_on_a_wrong_account_are_caught(old: str, new: str, message: str) -> None:
    result = round_trip()
    drafts = relabel(entries(record_run(result, IDS)), old, new)
    with pytest.raises(PnlError, match=f"^r {message}$"):
        decompose(result, MARKET, drafts)


def test_part_of_a_gain_booked_as_dividend_is_caught() -> None:
    result = round_trip()
    drafts = entries(record_run(result, IDS))
    for k, e in enumerate(drafts):
        if pnl := [n for n in e.lines if n.account.kind == "realized_pnl"]:
            (n,) = pnl  # 100 EUR at 11 becomes 99 + 1
            kept = replace(n, amount=D(-99), amount_sek=D(-1089))
            key = replace(n.account, kind="dividends")
            moved = replace(n, account=key, amount=D(-1), amount_sek=D(-11))
            drafts[k] = replace(e, lines=(*(x for x in e.lines if x is not n), kept, moved))
    with pytest.raises(PnlError, match=f"^r {D3} a: dividends 53.00, engine 42.00$"):
        decompose(result, MARKET, drafts)


def test_unallocated_capital_is_compared() -> None:
    bad = replace(golden(), start_unallocated_sek=D("20000.00"))
    drafts = entries(record_run(golden(), IDS))
    with pytest.raises(PnlError, match=f"^r {D0} unallocated: net capital 20000.01, engine 20000"):
        decompose(bad, GOLDEN_MARKET, drafts)


@pytest.mark.parametrize("cent", ["-0.01", "0.01"])
def test_a_partial_sale_must_remove_average_cost(cent: str) -> None:
    result = golden()
    drafts = entries(record_run(result, IDS))
    for k, e in enumerate(drafts):
        first = e.lines[0]
        if first.quantity == -52:  # 5200.00 of 40 000.00 for 400; the P&L takes the cent
            drafts[k] = shift(e, 0, len(e.lines) - 1, cent)
    removed = D("-5200.00") + D(cent)
    message = rf"^r {D2} a instrument 11: {removed} for -52 shares is not the average cost"
    with pytest.raises(PnlError, match=message):
        decompose(result, GOLDEN_MARKET, drafts)


def test_a_balanced_oversell_is_caught() -> None:
    result = round_trip()
    drafts = entries(record_run(result, IDS))
    for k, e in enumerate(drafts):
        if e.lines[0].quantity == -10:  # 11 shares at the average cost of 50: P&L 50 EUR
            position, *rest = e.lines
            position = replace(position, quantity=D(-11), amount=D(-550), amount_sek=D(-6050))
            rest = [replace(n, amount=D(-50), amount_sek=D(-550))
                    if n.account.kind == "realized_pnl" else n for n in rest]  # fmt: skip
            drafts[k] = replace(e, lines=(position, *rest))
    message = rf"^r {D3} a instrument 12: -550 for -11 shares is not the average cost"
    with pytest.raises(PnlError, match=message):
        decompose(result, MARKET, drafts)


def test_one_missing_cent_is_caught() -> None:
    result = round_trip()
    drafts = entries(record_run(result, IDS))
    i = next(i for i, e in enumerate(drafts) if e.entry_date == D1 and len(e.lines) == 5)
    j = next(j for j, n in enumerate(drafts[i].lines) if n.account.kind == "fx_costs")
    moved = shift(drafts[i], j, 0, "0.01")
    broken = copy.copy(drafts[i])
    object.__setattr__(broken, "lines", (*drafts[i].lines[:j], *moved.lines[j:]))
    drafts[i] = broken
    with pytest.raises(PnlError, match=rf"^r {D1} a: NAV - net capital -50.*explained P&L -50.01"):
        decompose(result, MARKET, drafts)


def test_postings_at_the_rate_of_another_day_are_caught() -> None:
    result = round_trip()
    late = [replace(f, fx_rate_sek=D("10.5")) if f.session == D3 else f
            for f in result.trader_fills]  # fmt: skip
    drafts = entries(record_run(replace(result, trader_fills=tuple(late)), IDS))
    with pytest.raises(PnlError, match=rf"^r {D3} a position EUR: rate 10.5, fixing 11$"):
        decompose(result, MARKET, drafts)


def test_wrong_market_data_is_caught_on_its_day() -> None:
    result, m = golden(), GOLDEN_MARKET
    shifted = [FxRate(f.base, f.quote, f.day + timedelta(days=1), f.rate) for f in m.fx_rates]
    shifted.append(FxRate("EUR", "SEK", D0, D(10)))
    fixings = [replace(f, rate=D("10.4")) if f.day == D3 else f for f in m.fx_rates]
    for bad, message in (
        (replace(m, fx_rates=shifted), rf"^r {D2} b dividends EUR: rate 10.5, fixing 10$"),
        # nothing foreign is posted on D3: only the valuation uses its fixing
        (replace(m, fx_rates=fixings), rf"^r {D3} b: NAV .*, engine "),
        (replace(m, bars={**m.bars, "AAA": m.bars["AAA"][:3]}, corporate_actions={}),
         rf"^r {D3} a: NAV .*, engine "),
    ):  # fmt: skip
        with pytest.raises(PnlError, match=message):
            decompose(result, bad)


def test_a_split_without_a_bar_moves_the_carried_close() -> None:
    result, m = golden(), GOLDEN_MARKET
    carried = replace(m, bars={**m.bars, "AAA": m.bars["AAA"][:3]})  # 112 * 16 = 1792
    assert decompose(result, carried) == decompose(result, m)


def test_a_non_terminating_carried_close() -> None:
    """10 EUR shares at 55 become 30 at 55/3 on a day without a bar."""
    market = MarketData(
        {"BBB": series(DAYS, ["50", "50", "55", None])},
        MARKET.fx_rates,
        {"BBB": CorporateActions(splits=(Split("BBB", D3, D(3)),))},
    )
    plan = {D0: {"BBB": "0.5"}, D1: {"BBB": "0.51"}, D2: {"BBB": "0.54"}}
    result = run([trader("a", plan, "1", ["BBB"])], DAYS, market.bars, capital="10000",
                 fx=market.fx_rates, actions=market.corporate_actions)  # fmt: skip
    row = decompose(result, market)[-1]
    assert result.equity_curve[-1].positions == {"BBB": D(30)}
    assert 0 < abs(row.positions - 6050) < D("1e-20")  # 30 * 18.33... * 11, not rounded
    assert result.equity_curve[-1].total_value_sek == D("11000.00")  # 4950 + 6050
    assert row.snapshot()["nav_sek"] == D("11000.00")


def test_a_held_position_needs_an_instrument_id_and_a_close() -> None:
    result = round_trip()
    drafts = entries(record_run(result, IDS))
    for ids, bars in (({}, MARKET.bars), (IDS, {})):
        with pytest.raises(PnlError, match=f"^r {D1} a: no symbol or close for instrument 12$"):
            decompose_run(result, drafts, ids, replace(MARKET, bars=bars))


def test_the_system_nav_is_compared_with_the_engine() -> None:
    result = golden()
    last = result.equity_curve[-1]
    off = replace(last, total_value_sek=last.total_value_sek + D("0.01"))
    bad = replace(result, equity_curve=(*result.equity_curve[:-1], off))
    with pytest.raises(PnlError, match=rf"^r {D3} system: NAV"):
        decompose(bad, GOLDEN_MARKET)


def test_lines_of_others_or_outside_the_sessions_are_caught() -> None:
    result = golden()
    drafts = entries(record_run(result, IDS))
    (cash, capital) = drafts[0].lines
    other = tuple(replace(n, account=replace(n.account, trader_id="x")) for n in (cash, capital))
    with pytest.raises(PnlError, match=f"^r {D0} x: the trader has no book"):
        decompose(result, GOLDEN_MARKET, [*drafts, replace(drafts[0], lines=other)])
    late = replace(drafts[0], entry_date=D3 + timedelta(days=1))
    with pytest.raises(PnlError, match=r"^r 2024-01-06: entries outside the sessions"):
        decompose(result, GOLDEN_MARKET, [*drafts, late])
