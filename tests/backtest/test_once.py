"""Schedule `once` in `run_backtest`: unbought slots are retried, each bought at most once."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal as D

import pytest
from engine_helpers import AAA, BBB, bar, cost_config, fx_series, weekdays
from multi_helpers import limits, series
from pydantic import ValidationError

from tradingbot.backtest.corporate_actions import CorporateActions, Split
from tradingbot.backtest.engine import BacktestResult, NoteReason, Schedule, run_backtest
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_types import EngineTrader
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.side import Side
from tradingbot.strategies.base import MarketSnapshot, PositionsView, TargetPortfolio
from tradingbot.strategies.registry import build_strategy
from tradingbot.traders.config import TraderConfig

DAYS = weekdays(date(2024, 1, 29), date(2024, 2, 9))
CCC = Instrument("CCC", "SE0000108656", "XSTO", "SEK")
ALL = {i.symbol: i for i in (AAA, BBB, CCC)}
N = len(DAYS)


def run(
    bars: Mapping[str, list[Bar]],
    weights: Mapping[str, str] | None = None,
    cash: str = "100000",
    actions: Mapping[str, CorporateActions] | None = None,
    strategy: object = None,
    last: int = N - 1,
) -> BacktestResult:
    params = {} if weights is None else {"weights": {s: D(w) for s, w in weights.items()}}
    return run_backtest(
        strategy=strategy or build_strategy("buy_and_hold", params, sorted(bars)),  # type: ignore[arg-type]
        instruments=[ALL[s] for s in bars],
        bars=bars,
        fx_rates=fx_series(DAYS, "10"),
        sessions=DAYS,
        start=DAYS[0],
        end=DAYS[last],
        schedule=Schedule.ONCE,
        initial_cash_sek=D(cash),
        cost_config=cost_config(),
        corporate_actions=actions,
    )


def prices(*head: str | None, rest: str) -> list[Bar]:
    return series(DAYS, [*head, *[rest] * (N - len(head))])


def _w(**weights: str) -> dict[str, str]:
    return weights


def buys(r: BacktestResult) -> list[tuple[str, int, D]]:
    assert all(f.side is Side.BUY for f in r.fills)  # `once` never sells
    assert len({f.symbol for f in r.fills}) == len(r.fills)  # each slot at most once
    assert all(v >= 0 for p in r.equity_curve for v in p.cash.values())
    return [(f.symbol, DAYS.index(f.session), f.quantity) for f in r.fills]


def test_missing_first_bar_is_retried_at_the_next_session_with_a_bar() -> None:
    # AAA triples meanwhile: the late slot is still 50 % of the initial cash, not of the NAV, and
    # AAA, far above its weight, is neither sold nor topped up.
    late = {"AAA": prices("100", "100", rest="300"), "CCC": prices(None, None, None, rest="100")}
    r = run(late)
    assert buys(r) == [("AAA", 1, D(500)), ("CCC", 4, D(499))]  # cash 49 975 for 499 x 100 + 24.95
    assert [d.as_of for d in r.decisions] == [DAYS[0], DAYS[3]]
    assert r.decisions[0].target.weights == {"AAA": D("0.5")}
    # only the first slot's costs and the cash limit reduce the late buy; counted as bought
    assert [(n.symbol, n.reason) for n in r.order_notes] == [("CCC", NoteReason.REDUCED_FOR_CASH)]
    before = {p.session: p for p in r.equity_curve}
    assert before[DAYS[3]].positions == {"AAA": D(500)}


def test_a_late_slot_does_not_change_what_is_already_bought() -> None:
    aaa = prices("100", "101", rest="90")
    ccc = prices(None, None, None, rest="100")
    with_late = run({"AAA": aaa, "CCC": ccc}, _w(AAA="0.4", CCC="0.4"))
    without = run({"AAA": aaa}, _w(AAA="0.4"))
    assert buys(with_late) == [("AAA", 1, D(400)), ("CCC", 4, D(400))]
    assert with_late.fills[0] == without.fills[0]
    assert with_late.equity_curve[:4] == without.equity_curve[:4]


def test_stale_first_session_is_retried() -> None:
    # A bar before the window, none on its first session: the target exists but is not tradable.
    stale = [bar(date(2024, 1, 26), "80"), *prices(None, rest="100")]
    assert buys(run({"CCC": stale}, _w(CCC="0.5"))) == [("CCC", 2, D(500))]


def test_several_missing_arrive_on_different_days() -> None:
    bars = {
        "AAA": prices(None, None, None, None, rest="50"),
        "BBB": prices(None, rest="20"),
        "CCC": prices("100", rest="100"),
    }
    r = run(bars, _w(AAA="0.2", BBB="0.2", CCC="0.2"))
    assert buys(r) == [("CCC", 1, D(200)), ("BBB", 2, D(100)), ("AAA", 5, D(400))]
    assert [d.as_of for d in r.decisions] == [DAYS[0], DAYS[1], DAYS[4]]


def test_every_symbol_missing_on_the_first_session() -> None:
    late = prices(None, None, rest="100")
    r = run({"AAA": late, "CCC": late}, _w(AAA="0.4", CCC="0.4"))
    assert buys(r) == [("AAA", 3, D(400)), ("CCC", 3, D(400))]


def test_missing_for_good_stays_cash() -> None:
    r = run({"AAA": prices(rest="100"), "CCC": []})
    assert buys(r) == [("AAA", 1, D(500))]
    assert len(r.decisions) == 1 and r.order_notes == ()
    assert r.equity_curve[-1].cash["SEK"] == D("49975.00")


def test_first_bar_on_the_last_session_is_not_bought() -> None:
    r = run({"CCC": prices(*[None] * (N - 1), rest="100")})
    assert buys(r) == [] and len(r.decisions) == 1 and r.order_notes == ()


def test_the_decision_cannot_see_later_bars() -> None:
    # Sized at the first close it sees (100), filled at the next open (125), also when all
    # later bars change.
    first = {"CCC": prices(None, "100", "125", rest="7")}
    other = {"CCC": prices(None, "100", "125", rest="900")}
    short = {"CCC": prices(None, "100", "125", rest="7")[:2]}
    for bars, last in ((first, N - 1), (other, N - 1), (short, 2)):
        assert buys(run(bars, _w(CCC="0.4"), last=last)) == [("CCC", 2, D(400))]


def test_reduced_buy_counts_as_bought() -> None:
    # Initial buy cut by the 10 % gap at the open; later falls and fresh room do not top it up.
    r = run({"AAA": prices("100", "110", rest="10")})
    assert buys(r) == [("AAA", 1, D(908))]
    assert [n.reason for n in r.order_notes] == [NoteReason.REDUCED_FOR_CASH]
    assert len(r.decisions) == 1


def test_skipped_for_cash_is_retried_until_bought() -> None:
    # 100 SEK cash, price 100: 1 share plus the 10.00 minimum does not fit until it costs 50.
    r = run({"CCC": prices("100", "100", "100", rest="50")}, cash="100")
    assert buys(r) == [("CCC", 3, D(1))]
    # skipped at sessions 1 and 2, noted once
    assert [(DAYS.index(n.session), n.reason) for n in r.order_notes] == [
        (1, NoteReason.SKIPPED_NO_CASH)
    ]
    assert len(r.decisions) == 1  # a wanted slot keeps its weight, the strategy is not asked again


def test_repeated_skips_are_noted_once_per_slot() -> None:
    # 9 SEK per slot; one share plus the 10.00 minimum never fits in 18 SEK.
    r = run({"AAA": prices(rest="9"), "CCC": prices(None, rest="8.5")}, cash="18")
    assert buys(r) == [] and [(n.symbol, n.reason) for n in r.order_notes] == [
        ("AAA", NoteReason.SKIPPED_NO_CASH),
        ("CCC", NoteReason.SKIPPED_NO_CASH),
    ]


def test_zero_shares_are_retried() -> None:
    r = run({"CCC": prices("6000", "6000", rest="100")}, _w(CCC="0.05"))
    assert buys(r) == [("CCC", 3, D(50))] and r.order_notes == ()


def test_order_dropped_after_a_split_is_retried() -> None:
    split = {"CCC": CorporateActions((), (Split("CCC", DAYS[1], D("0.1")),))}
    r = run({"CCC": prices("10000", rest="50000")}, _w(CCC="0.5"), actions=split)
    assert [n.reason for n in r.order_notes] == [NoteReason.DROPPED_AFTER_SPLIT]
    assert buys(r) == [("CCC", 2, D(1))]


def test_a_deferred_order_is_not_replanned_or_cancelled_by_a_later_slot() -> None:
    # AAA keeps its 400 shares at the doubled price, cut to the cash that is left.
    bars = {"AAA": prices("100", None, None, None, rest="200"), "CCC": prices(None, rest="100")}
    r = run(bars, _w(AAA="0.4", CCC="0.4"))
    assert buys(r) == [("CCC", 2, D(400)), ("AAA", 4, D(299))]
    assert [n.reason for n in r.order_notes] == [
        NoteReason.DEFERRED_NO_BAR,
        NoteReason.REDUCED_FOR_CASH,
    ]


class Flip:
    """Wants a symbol only from `day` on."""

    name = "flip"
    version = "1"

    def __init__(self, day: date) -> None:
        self.day = day

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        return TargetPortfolio({"AAA": D("0.4")} if as_of >= self.day else {})


def test_a_tradable_symbol_the_strategy_did_not_want_is_not_bought_later() -> None:
    bars = {"AAA": prices(rest="100"), "CCC": prices(None, None, rest="100")}
    r = run(bars, strategy=Flip(DAYS[1]))
    assert buys(r) == [] and [d.as_of for d in r.decisions] == [DAYS[0], DAYS[2]]


@pytest.mark.parametrize(
    ("bars", "cash", "bought"),
    [
        (prices(None, rest="100"), "100000", 999),
        (prices("200000", "200000", rest="100"), "100000", 999),  # zero shares at first
        (prices("100", "100", rest="50"), "100", 1),  # no cash for 1 share plus 10.00
    ],
    ids=["missing bar", "zero shares", "no cash"],
)
def test_multi_engine_does_not_retry(bars: list[Bar], cash: str, bought: int) -> None:
    assert [q for _, _, q in buys(run({"CCC": bars}, cash=cash))] == [D(bought)]
    strategy = build_strategy("buy_and_hold", {}, ["CCC"])
    r = run_multi_backtest(
        traders=[EngineTrader("t", strategy, ("CCC",), Schedule.ONCE, D(1))],
        risk_config=limits(),
        run_id="r",
        instruments=[CCC],
        bars={"CCC": bars},
        fx_rates=[],
        sessions=DAYS,
        start=DAYS[0],
        end=DAYS[-1],
        initial_cash_sek=D(cash),
        cost_config=cost_config(),
    )
    assert r.fills == ()
    assert len(r.decisions) == 1


def test_no_trader_can_be_configured_with_once() -> None:
    config = {"id": "t", "strategy": "buy_and_hold", "universe": ["CCC"], "budget_share": "1",
              "approval": "manual", "account": "a", "enabled": True}  # fmt: skip
    TraderConfig.model_validate(config | {"schedule": "monthly"})
    with pytest.raises(ValidationError, match="schedule"):
        TraderConfig.model_validate(config | {"schedule": "once"})
