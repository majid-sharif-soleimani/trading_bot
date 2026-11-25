"""Pins config/gate/ to docs/design/gate-protocol.md and config/costs.yaml."""

from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from tradingbot.backtest.costs import load_cost_config
from tradingbot.data.universe import load_universe
from tradingbot.risk.config import load_risk_config
from tradingbot.traders.config import load_traders

CONFIG = Path(__file__).resolve().parents[1] / "config"
GATE = CONFIG / "gate"
ETFS = ["EUNL", "XMEU", "XACT-SVERIGE", "IS3N", "XGLE"]
NO_EUNL = ETFS[1:]
TREND = {"window": 200}
TOP3 = {"lookback": 126, "skip": 0, "top_n": 3}
TOP1 = TOP3 | {"top_n": 1}
Expected = list[tuple[str, dict[str, int], list[str], D]]
FILES: dict[str, Expected] = {
    "trend.yaml": [("trend", TREND, ETFS, D(1))],
    "momentum.yaml": [("momentum", TOP3, ETFS, D(1))],
    "pair.yaml": [("trend", TREND, ETFS, D("0.5")), ("momentum", TOP3, ETFS, D("0.5"))],
    "diagnostic-trend-no-eunl.yaml": [("trend", TREND, NO_EUNL, D(1))],
    "diagnostic-momentum-no-eunl.yaml": [("momentum", TOP3, NO_EUNL, D(1))],
    "diagnostic-momentum-top1.yaml": [("momentum", TOP1, ETFS, D(1))],
}


def test_every_file_is_pinned() -> None:
    assert {p.name for p in GATE.iterdir()} == {*FILES, "costs-stress.yaml", "snapshot.yaml"}


@pytest.mark.parametrize("name", FILES)
def test_traders(name: str) -> None:
    universe = load_universe(CONFIG / "universe.yaml")
    traders = load_traders(GATE / name, [e.instrument.symbol for e in universe]).traders
    assert [(t.strategy, t.params, t.universe, t.budget_share) for t in traders] == FILES[name]
    for t in traders:
        assert t.id == t.strategy
        assert (t.schedule, t.approval, t.account) == ("monthly", "manual", "gate-account")
        assert t.enabled and t.allocations is None


def test_values_are_those_of_the_protocol() -> None:
    text = (CONFIG.parent / "docs" / "design" / "gate-protocol.md").read_text(encoding="utf-8")
    for line in (
        f"**Universe:** {', '.join(ETFS)}; no stocks.",
        "trend (window 200) and momentum (lookback 126, skip 0, top_n 3), monthly, share 1",
        "SEK commission minimum 49, slippage 20 bps, FX fee doubled",
    ):
        assert line in text, f"gate-protocol.md no longer says {line!r}; check config/gate/"
    (bench,) = [e for e in load_universe(CONFIG / "universe.yaml") if e.benchmark]
    assert bench.instrument.symbol == "EUNL"


def test_base_costs_the_protocol_relies_on() -> None:
    costs = load_cost_config(CONFIG / "costs.yaml")
    rules = {m: (r.currency, r.rate, r.minimum, r.max_rate) for m, r in costs.commission.items()}
    assert rules["XSTO"] == ("SEK", D("0.0005"), D(10), D("0.01"))
    assert rules["XETR"] == ("EUR", D("0.0005"), D(3), D("0.01"))
    assert {m: r[2] for m, r in rules.items()} == {
        "XSTO": D(10), "XETR": D(3), "XAMS": D(3), "XPAR": D(3), "XLON": D(3), "XSWX": D(10),
    }  # fmt: skip
    assert costs.default_commission is None
    assert (costs.slippage.default_bps, costs.slippage.per_mic) == (D(10), {})
    assert (costs.fx.rate, costs.fx.minimum_sek) == (D("0.00002"), D(20))


def test_risk_limits_the_protocol_relies_on() -> None:
    limits = load_risk_config(CONFIG / "risk.yaml").model_dump()
    caps = limits.pop("symbol_weight_caps")
    assert limits == {
        "trader_max_drawdown": D("0.20"),
        "system_max_drawdown": D("0.15"),
        "max_symbol_weight": D(1),
        "max_symbol_capital_share": D("0.40"),
        "max_cost_share": D("0.005"),
        "max_order_share": D("0.5"),
    }
    assert not set(caps) & set(ETFS)  # per-symbol caps are for stocks only


def test_stress_costs_change_only_the_protocol_values() -> None:
    expected: dict[str, Any] = load_cost_config(CONFIG / "costs.yaml").model_dump()
    assert expected["commission"]["XSTO"]["currency"] == "SEK"
    expected["commission"]["XSTO"]["minimum"] = D(49)
    expected["slippage"]["default_bps"] = D(20)
    expected["fx"]["rate"] *= 2
    expected["fx"]["minimum_sek"] *= 2
    stress = load_cost_config(GATE / "costs-stress.yaml").model_dump()
    assert stress == expected
    assert stress["slippage"]["per_mic"] == {}
    assert stress["fx"] == {"rate": D("0.00004"), "minimum_sek": D(40)}
