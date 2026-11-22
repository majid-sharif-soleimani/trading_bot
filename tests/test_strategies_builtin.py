from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from tradingbot.domain.market import Bar
from tradingbot.strategies import MarketSnapshot, PositionsView
from tradingbot.strategies.registry import build_strategy

D0 = date(2024, 1, 1)
POS = PositionsView({})


def bars(prices: list[str | int], start: int = 0) -> list[Bar]:
    out = []
    for i, p in enumerate(prices):
        x = D(p)
        out.append(Bar(D0 + timedelta(days=start + i), x, x, x, x, x, 1))
    return out


def run(
    name: str,
    params: dict[str, object],
    universe: list[str],
    data: dict[str, list[Bar]],
    n: int | None = None,
) -> dict[str, D]:
    n = n if n is not None else max(len(v) for v in data.values()) if data else 1
    as_of = D0 + timedelta(days=n - 1)
    snap = MarketSnapshot(as_of, data)
    return dict(build_strategy(name, params, universe).target_weights(as_of, snap, POS).weights)


def test_bh_default_and_quantization() -> None:
    data = {s: bars([10, 11]) for s in "ABC"}
    w = run("buy_and_hold", {}, list("ABC"), data)
    assert w == {s: D("0.333333") for s in "ABC"}
    assert sum(w.values()) < 1


def test_bh_custom_and_missing_symbol() -> None:
    data = {"A": bars([10]), "B": []}
    w = run("buy_and_hold", {"weights": {"A": 0.6, "B": D("0.4")}}, ["A", "B", "C"], data, n=1)
    assert w == {"A": D("0.6")}


@pytest.mark.parametrize(
    ("weights", "msg"),
    [
        ({"A": D("0.7"), "B": D("0.4")}, "sum to at most 1"),
        ({"Z": D("0.1")}, "outside universe"),
        ({"A": D("-0.1")}, "within"),
        ({"A": D("0.1234567")}, "6 decimal places"),
        ({"A": 0.1234567}, "6 decimal places"),
    ],
)
def test_bh_bad_weights(weights: dict[str, object], msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        build_strategy("buy_and_hold", {"weights": weights}, ["A", "B"])


def test_bh_yaml_int_weight() -> None:
    assert run("buy_and_hold", {"weights": {"A": 1}}, ["A"], {"A": bars([1])}) == {"A": D(1)}


def test_trend_above_below_equal_short() -> None:
    up = bars([1, 1, 1, 4])  # sma(4)=1.75, last 4 > sma
    down = bars([4, 4, 4, 1])
    flat = bars([2, 2, 2, 2])  # equal -> cash
    short = bars([1, 9])
    data = {"U": up, "D": down, "F": flat, "S": short}
    w = run("trend", {"window": 4}, list(data), {**data, "S": short}, n=4)
    assert w == {"U": D("0.25")}


def test_trend_sma_includes_latest_and_window_exact() -> None:
    data = {"A": bars([1, 3])}
    assert run("trend", {"window": 2}, ["A"], data) == {"A": D("1")}
    assert run("trend", {"window": 3}, ["A"], data) == {}


def test_trend_absent_symbol_is_cash() -> None:
    assert run("trend", {"window": 2}, ["A", "B"], {"A": bars([1, 2])}) == {"A": D("0.5")}


def test_momentum_ranking_and_top_n() -> None:
    data = {"A": bars([10, 12]), "B": bars([10, 15]), "C": bars([10, 11])}
    assert run("momentum", {"lookback": 1}, list(data), data) == {"B": D(1)}
    w = run("momentum", {"lookback": 1, "top_n": 2}, list(data), data)
    assert w == {"B": D("0.5"), "A": D("0.5")}


def test_momentum_ties_by_name_and_quantization() -> None:
    data = {s: bars([10, 11]) for s in ("C", "A", "B")}
    w = run("momentum", {"lookback": 1, "top_n": 2}, ["C", "A", "B"], data)
    assert set(w) == {"A", "B"}
    w3 = run("momentum", {"lookback": 1, "top_n": 3}, ["C", "A", "B"], data)
    assert set(w3.values()) == {D("0.333333")}


def test_momentum_skip_and_insufficient_history() -> None:
    # closes 10, 20, 10: skip=1 -> 20/10 = 2 for A; B (short) not eligible
    data = {"A": bars([10, 20, 10]), "B": bars([5, 50])}
    w = run("momentum", {"lookback": 1, "skip": 1}, ["A", "B"], data, n=3)
    assert w == {"A": D(1)}
    assert run("momentum", {"lookback": 5}, ["A", "B"], data, n=3) == {}


def test_momentum_partial_eligible_leaves_cash() -> None:
    data = {"A": bars([10, 12]), "B": bars([10])}
    w = run("momentum", {"lookback": 1, "top_n": 2}, ["A", "B"], data, n=2)
    assert w == {"A": D("0.5")}


def test_carry_forward_last_bar() -> None:
    data = {"A": bars([1, 1, 5]), "B": bars([1, 3])}  # B stale, above SMA on its last bar
    w = run("trend", {"window": 2}, ["A", "B"], data, n=3)
    assert w == {"A": D("0.5"), "B": D("0.5")}


def test_future_bars_ignored() -> None:
    base = {"A": bars([10, 11]), "B": bars([10, 10])}
    fut = {"A": bars([10, 11, 1]), "B": bars([10, 10, 10**9])}
    as_of = D0 + timedelta(days=1)
    for name, p in (("trend", {"window": 2}), ("momentum", {"lookback": 1})):
        s = build_strategy(name, p, ["A", "B"])
        a = s.target_weights(as_of, MarketSnapshot(as_of, base), POS)
        b = s.target_weights(as_of, MarketSnapshot(as_of, fut), POS)
        assert a == b


def test_as_of_mismatch() -> None:
    snap = MarketSnapshot(D0, {"A": bars([1])})
    s = build_strategy("trend", {"window": 1}, ["A"])
    with pytest.raises(ValueError):
        s.target_weights(D0 + timedelta(days=1), snap, POS)


def test_registry() -> None:
    for n in ("buy_and_hold", "trend", "momentum"):
        s = build_strategy(n, {}, ["A"])
        assert (s.name, s.version) == (n, "1")
    with pytest.raises(ValueError, match="unknown strategy"):
        build_strategy("nope", {}, ["A"])


@pytest.mark.parametrize(
    ("name", "params", "universe", "msg"),
    [
        ("trend", {"window": 0}, ["A"], "window"),
        ("trend", {"window": "5"}, ["A"], "window"),
        ("trend", {"bogus": 1}, ["A"], "bogus"),
        ("momentum", {"top_n": 2}, ["A"], "top_n"),
        ("momentum", {"lookback": -1}, ["A"], "lookback"),
        ("momentum", {"skip": -1}, ["A"], "skip"),
        ("trend", {}, [], "empty"),
        ("trend", {}, ["A", "A"], "duplicates"),
    ],
)
def test_registry_bad_params(
    name: str, params: dict[str, object], universe: list[str], msg: str
) -> None:
    with pytest.raises(ValueError, match=msg):
        build_strategy(name, params, universe)


def test_momentum_nonpositive_start_ineligible() -> None:
    a = Bar(D0, D(1), D(1), D(1), D(1), D("0.0000001"), 1)
    a2 = Bar(D0 + timedelta(days=1), D(1), D(1), D(1), D(1), D(1), 1)
    object.__setattr__(a, "adj_close", D(0))
    data = {"A": [a, a2], "B": bars([10, 11])}
    assert run("momentum", {"lookback": 1}, ["A", "B"], data) == {"B": D(1)}
