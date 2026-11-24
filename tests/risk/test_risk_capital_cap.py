"""Rule 5 on total capital: one symbol across all traders."""

import random
from decimal import Decimal as D
from fractions import Fraction as F

import pytest

from tradingbot.risk import RiskAction, RiskConfig, RiskRule, SystemStatus, TraderRiskInput
from tradingbot.risk import check_targets as check

CFG = RiskConfig(
    trader_max_drawdown=D("0.20"),
    system_max_drawdown=D("0.15"),
    max_symbol_weight=D(1),
    max_symbol_capital_share=D("0.40"),
    symbol_weight_caps={"CAP": D("0.25")},
    max_cost_share=D("0.005"),
)
OK = SystemStatus(False, True, True, True, D(100), D(100))
HALT = SystemStatus(True, True, True, True, D(100), D(100))


def trader(
    tid: str, weights: dict[str, str], nav_sek: str, nav: str = "100", disabled: bool = False
) -> TraderRiskInput:
    w = {s: D(v) for s, v in weights.items()}
    return TraderRiskInput(tid, w, D(nav), D(100), D(nav_sek), disabled)


def test_at_limit_passes_untouched() -> None:
    ts = [trader("a", {"AAA": "0.4"}, "500"), trader("b", {"AAA": "0.4"}, "500")]
    tc = check(OK, ts, CFG, held_sek={"a": {}, "b": {}}, capital_sek=D(1000))
    assert tc.decisions == () and tc.targets["b"].weights == {"AAA": D("0.4")}


def test_two_traders_stacking_one_symbol_scaled_pro_rata() -> None:
    ts = [
        trader("a", {"AAA": "1"}, "300"),
        trader("b", {"AAA": "0.75", "BBB": "0.25"}, "400"),
        trader("c", {"BBB": "0.5"}, "300"),
    ]
    tc = check(OK, ts, CFG, held_sek={"a": {}, "b": {}, "c": {}}, capital_sek=D(1000))
    # planned 300 + 300 = 600 > 400: factor 2/3, rounded down.
    assert tc.targets["a"].weights == {"AAA": D("0.666666")}
    assert tc.targets["b"].weights == {"AAA": D("0.5"), "BBB": D("0.25")}
    assert tc.targets["c"].weights == {"BBB": D("0.5")}
    assert [(d.rule, d.action, d.trader_id, d.symbol) for d in tc.decisions] == [
        (RiskRule.SYMBOL_CAP, RiskAction.TRIMMED, "a", "AAA"),
        (RiskRule.SYMBOL_CAP, RiskAction.TRIMMED, "b", "AAA"),
    ]
    assert dict(tc.decisions[0].details) == {
        "weight": "1",
        "scaled_weight": "0.666666",
        "held_sek": "0",
        "planned_sek": "600",
        "limit_sek": "400",
    }


def test_non_decider_holdings_count() -> None:
    held = {"a": {"AAA": D(999)}, "x": {"AAA": D(200)}, "y": {"AAA": D(100), "BBB": D(400)}}
    tc = check(OK, [trader("a", {"AAA": "0.5"}, "400")], CFG, held_sek=held, capital_sek=D(1000))
    # 300 held by x and y; a's own holdings are replaced by its target: 100 / 400.
    assert tc.targets["a"].weights == {"AAA": D("0.25")}
    assert tc.decisions[0].details["held_sek"] == "300"


def test_held_at_or_above_limit_gives_weight_zero() -> None:
    for value in ("400", "700"):
        held = {"a": {}, "x": {"AAA": D(value)}}
        tc = check(
            OK,
            [trader("a", {"AAA": "0.1", "BBB": "0.1"}, "300")],
            CFG,
            held_sek=held,
            capital_sek=D(1000),
        )
        assert tc.targets["a"].weights == {"BBB": D("0.1")}
        assert [d.details["scaled_weight"] for d in tc.decisions] == ["0"]
    tc = check(OK, [trader("a", {"BBB": "0.1"}, "300")], CFG, held_sek=held, capital_sek=D(1000))
    assert tc.decisions == ()  # drift above the limit with no plan is not trimmed


def test_rejected_trader_holdings_count() -> None:
    ts = [trader("a", {"AAA": "1"}, "400"), trader("r", {"AAA": "0", "BBB": "-1"}, "400")]
    tc = check(OK, ts, CFG, held_sek={"a": {}, "r": {"AAA": D(300)}}, capital_sek=D(1000))
    assert set(tc.targets) == {"a"}
    assert tc.targets["a"].weights == {"AAA": D("0.25")}  # 100 / 400
    assert [(d.rule, d.trader_id) for d in tc.decisions] == [
        (RiskRule.LONG_ONLY, "r"),
        (RiskRule.SYMBOL_CAP, "a"),
    ]


def test_missing_holdings_entry_of_a_decider_is_an_error() -> None:
    with pytest.raises(ValueError, match="no entry for trader r"):
        check(OK, [trader("r", {"BBB": "-1"}, "400")], CFG, held_sek={}, capital_sek=D(1000))


def test_disabled_trader_moving_to_cash_does_not_count() -> None:
    ts = [
        trader("a", {"AAA": "1"}, "400"),
        trader("off", {"AAA": "1"}, "300", disabled=True),
        trader("past", {"AAA": "1"}, "300", nav="79"),
    ]
    held = {"a": {}, "off": {"AAA": D(300)}, "past": {"AAA": D(300)}}
    tc = check(OK, ts, CFG, held_sek=held, capital_sek=D(1000))
    assert tc.targets["a"].weights == {"AAA": D(1)}
    assert tc.targets["off"].weights == tc.targets["past"].weights == {}


def test_applied_after_trader_cap() -> None:
    ts = [trader("a", {"CAP": "1"}, "800"), trader("b", {"CAP": "1"}, "1000")]
    tc = check(OK, ts, CFG, held_sek={"a": {}, "b": {}}, capital_sek=D(1000))
    # Trader caps first (0.25 each, planned 450), then 400 / 450.
    assert tc.targets["a"].weights == {"CAP": D("0.222222")}
    assert [(d.trader_id, d.details["weight"]) for d in tc.decisions] == [
        ("a", "1"),
        ("b", "1"),
        ("a", "0.25"),
        ("b", "0.25"),
    ]


def test_zero_nav_plans_nothing() -> None:
    held = {"a": {}, "x": {"AAA": D(900)}}
    tc = check(OK, [trader("a", {"AAA": "1"}, "0")], CFG, held_sek=held, capital_sek=D(1000))
    assert tc.decisions == () and tc.targets["a"].weights == {"AAA": D(1)}


def test_tiny_excess_is_not_rounded_away() -> None:
    nav = "400." + "0" * 30 + "1"  # more digits than the default context
    tc = check(OK, [trader("a", {"AAA": "1"}, nav)], CFG, held_sek={"a": {}}, capital_sek=D(1000))
    assert tc.targets["a"].weights == {"AAA": D("0.999999")}
    # The logged amount rounds up at 8 dp: never "400 above 400".
    details = tc.decisions[0].details
    assert (details["planned_sek"], details["limit_sek"]) == ("400.00000001", "400")
    assert "planned 400.00000001 SEK above" in tc.decisions[0].reason
    held = {"a": {}, "x": {"AAA": D("400") + D("1e-20")}}
    tc = check(OK, [trader("a", {"AAA": "1"}, "1")], CFG, held_sek=held, capital_sek=D(1000))
    assert tc.decisions[0].details["held_sek"] == "400.00000001"


def test_disabled_trader_still_holding_counts_again_when_not_a_decider() -> None:
    a = trader("a", {"AAA": "1"}, "400")
    off = trader("off", {"AAA": "1"}, "300", disabled=True)
    held: dict[str, dict[str, D]] = {"a": {}, "off": {"AAA": D(300)}}
    first = check(OK, [a, off], CFG, held_sek=held, capital_sek=D(1000))
    assert first.targets["a"].weights == {"AAA": D(1)}  # off is moving to cash
    # The exit did not happen and off does not decide: its 300 SEK count again.
    later = check(OK, [a], CFG, held_sek=held, capital_sek=D(1000))
    assert later.targets["a"].weights == {"AAA": D("0.25")}


@pytest.mark.parametrize(
    ("nav", "held", "capital", "match"),
    [
        ("NaN", {}, "1000", "nav_sek of a must be a finite"),
        ("-1", {}, "1000", "nav_sek of a must be >= 0"),
        ("1", {"AAA": D("Infinity")}, "1000", "held_sek of x in AAA must be a finite"),
        ("1", {"AAA": D(-1)}, "1000", "held_sek of x in AAA must be >= 0"),
        ("1", {"AAA": 1.0}, "1000", "held_sek of x in AAA must be a finite"),
        ("1", {"aaa": D(1)}, "1000", "invalid symbol 'aaa'"),  # would dodge the AAA cap
        ("1", {}, "0", "capital_sek must be > 0"),
        ("1", {}, "sNaN", "capital_sek must be a finite"),
    ],
)
def test_inputs_validated_but_never_mask_a_halt(
    nav: str, held: dict[str, D], capital: str, match: str
) -> None:
    ts = [trader("a", {"AAA": "1"}, nav, nav="79")]
    with pytest.raises(ValueError, match=match):
        check(OK, ts, CFG, held_sek={"a": {}, "x": held}, capital_sek=D(capital))
    tc = check(HALT, ts, CFG, held_sek={"a": {}, "x": held}, capital_sek=D(capital))
    assert tc.halted and not tc.targets and tc.newly_disabled == {"a"}


def test_property_planned_plus_held_never_exceeds_cap() -> None:
    rng = random.Random(36)
    syms = ["AAA", "BBB", "CCC"]
    trimmed = over_held = 0
    for _ in range(1000):
        ts: list[TraderRiskInput] = []
        held: dict[str, dict[str, D]] = {}
        rejected: set[str] = set()
        for i in range(rng.randint(1, 6)):
            tid, kind = f"t{i}", rng.choice(["ok", "ok", "ok", "reject", "disabled", "idle"])
            held[tid] = {s: D(rng.randint(0, 20000)) / D(7) for s in syms if rng.random() < 0.5}
            if kind == "idle":
                continue
            w = {s: D(rng.randint(0, 333333)).scaleb(-6) for s in syms}
            if kind == "reject":
                w["AAA"] = D(-1)
                rejected.add(tid)
            nav = D(rng.randint(0, 100000)) / D(3)
            ts.append(TraderRiskInput(tid, w, D(1), D(1), nav, kind == "disabled"))
        capital = D(rng.randint(2000, 120000))
        tc = check(OK, ts, CFG, held_sek=held, capital_sek=capital)
        navs = {t.trader_id: t.nav_sek for t in ts}
        raw = {t.trader_id: t.weights for t in ts}
        fixed = [h for tid, h in held.items() if tid not in navs or tid in rejected]
        assert set(tc.targets) == set(navs) - rejected
        for s in syms:
            limit = F(CFG.max_symbol_capital_share) * F(capital)
            kept = sum((F(h.get(s, D(0))) for h in fixed), F(0))
            after = {t: p.weights.get(s, D(0)) for t, p in tc.targets.items()}
            planned = sum((F(w) * F(navs[t]) for t, w in after.items()), F(0))
            assert kept + planned <= limit or (kept > limit and planned == 0)
            over_held += kept > limit
            cuts = [d for d in tc.decisions if d.symbol == s and d.rule is RiskRule.SYMBOL_CAP]
            if cuts:
                trimmed += 1
                # Never below the limit by more than the 6 dp rounding.
                assert planned >= limit - kept - F(sum(navs.values(), D(0))) / 10**6
                assert len({d.trader_id for d in cuts}) == len(cuts)
            else:
                active = {t.trader_id for t in ts if not t.disabled} - rejected
                assert all(after[t] == raw[t][s] for t in active)
    assert trimmed > 50 and over_held > 20
