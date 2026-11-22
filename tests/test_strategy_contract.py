from datetime import date, timedelta
from decimal import Decimal

import pytest

from tradingbot.domain.market import Bar
from tradingbot.strategies import MarketSnapshot, PositionsView, Strategy, TargetPortfolio

D0 = date(2024, 1, 1)


def bar(i: int) -> Bar:
    p = Decimal(100 + i)
    return Bar(D0 + timedelta(days=i), p, p, p, p, p, 1)


def series(n: int) -> list[Bar]:
    return [bar(i) for i in range(n)]


AS_OF = D0 + timedelta(days=4)


def test_future_bars_unreachable() -> None:
    src = series(10)
    snap = MarketSnapshot(AS_OF, {"A": src})
    assert len(snap.bars("A")) == 5
    assert snap.last_bar("A") == bar(4)
    assert len(snap.closes("A")) == 5
    assert len(snap.adj_closes("A", 100)) == 5
    assert snap.closes("A", 2) == (Decimal(103), Decimal(104))
    assert snap.closes("A", 0) == ()
    assert snap.has_bar_on("A", AS_OF)
    with pytest.raises(ValueError):
        snap.has_bar_on("A", AS_OF + timedelta(days=1))
    with pytest.raises(KeyError):
        snap.bars("Z")


def test_source_mutation_does_not_leak() -> None:
    src = series(3)
    snap = MarketSnapshot(AS_OF, {"A": src})
    src.append(bar(3))
    src.clear()
    assert len(snap.bars("A")) == 3


def test_missing_bar_on_as_of_visible() -> None:
    snap = MarketSnapshot(AS_OF, {"A": series(3)})
    assert not snap.has_bar_on("A", AS_OF)


def test_rejects_unordered_or_duplicate_days() -> None:
    with pytest.raises(ValueError):
        MarketSnapshot(AS_OF, {"A": [bar(1), bar(0)]})
    with pytest.raises(ValueError):
        MarketSnapshot(AS_OF, {"A": [bar(1), bar(1)]})


class Greedy:
    name = "greedy"
    version = "1"

    def target_weights(
        self, as_of: date, market: MarketSnapshot, positions: PositionsView
    ) -> TargetPortfolio:
        assert len(market.bars("A")) == 5
        with pytest.raises(ValueError):
            market.has_bar_on("A", as_of + timedelta(days=1))
        return TargetPortfolio({"A": Decimal("0.5")})


def test_toy_strategy_satisfies_protocol() -> None:
    strat: Strategy = Greedy()
    snap = MarketSnapshot(AS_OF, {"A": series(10)})
    out = strat.target_weights(AS_OF, snap, PositionsView({}))
    assert out.cash_weight == Decimal("0.5")
    out.validate_against(snap)


@pytest.mark.parametrize(
    "weights",
    [
        {"A": Decimal("-0.1")},
        {"A": Decimal("1.1")},
        {"A": Decimal("0.6"), "B": Decimal("0.5")},
        {"A": 0.5},
        {"A": Decimal("NaN")},
        {"A": Decimal("Infinity")},
        {" ": Decimal("0.5")},
        {1: Decimal("0.5")},
        {f"S{i}": Decimal(1) / 7 for i in range(7)},
        {
            "A": Decimal("0.5000000000000000000000000001"),
            "B": Decimal("0.5000000000000000000000000001"),
        },
    ],
)
def test_target_portfolio_rejects(weights: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        TargetPortfolio(weights)  # type: ignore[arg-type]


def test_target_portfolio_accepts() -> None:
    full = TargetPortfolio({"A": Decimal("0.6"), "B": Decimal("0.4")})
    assert full.cash_weight == 0
    assert TargetPortfolio({}).cash_weight == 1


def test_target_portfolio_immutable_and_validates_symbols() -> None:
    w = {"A": Decimal("0.5")}
    tp = TargetPortfolio(w)
    w["B"] = Decimal("0.9")
    assert "B" not in tp.weights
    with pytest.raises(TypeError):
        tp.weights["B"] = Decimal(0)  # type: ignore[index]
    with pytest.raises(ValueError):
        tp.validate_against(MarketSnapshot(AS_OF, {"Z": series(2)}))


def test_positions_view() -> None:
    pv = PositionsView({"A": Decimal(3)})
    assert pv.quantity("A") == 3
    assert pv.quantity("B") == 0
    assert pv.symbols == ("A",)
    with pytest.raises(ValueError):
        PositionsView({"A": Decimal(-1)})


def test_unordered_beyond_as_of_rejected() -> None:
    with pytest.raises(ValueError):
        MarketSnapshot(AS_OF, {"A": [bar(1), bar(6), bar(2)]})


def test_all_future_symbol_and_boundary_bar() -> None:
    snap = MarketSnapshot(AS_OF, {"A": [bar(6), bar(7)], "B": series(5)})
    assert snap.bars("A") == ()
    assert snap.last_bar("A") is None
    assert snap.closes("A", 3) == ()
    assert snap.last_bar("B") == bar(4)


def test_negative_lookback_raises() -> None:
    snap = MarketSnapshot(AS_OF, {"A": series(3)})
    with pytest.raises(ValueError):
        snap.closes("A", -1)
    with pytest.raises(ValueError):
        snap.adj_closes("A", -1)


def test_immutability() -> None:
    snap = MarketSnapshot(AS_OF, {"A": series(3)})
    assert isinstance(snap.bars("A"), tuple)
    with pytest.raises(AttributeError):
        snap.bars("A").append(bar(0))  # type: ignore[attr-defined]
    with pytest.raises(TypeError):
        snap._bars["B"] = ()  # type: ignore[index]
    pv = PositionsView({"A": Decimal(1)})
    with pytest.raises(TypeError):
        pv._q["A"] = Decimal(2)  # type: ignore[index]
    with pytest.raises(TypeError):
        hash(TargetPortfolio({}))


@pytest.mark.parametrize(
    "q",
    [
        {"": Decimal(1)},
        {1: Decimal(1)},
        {"A": 1.0},
        {"A": Decimal("NaN")},
        {"A": Decimal("Infinity")},
    ],
)
def test_positions_reject_bad_input(q: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        PositionsView(q)  # type: ignore[arg-type]
