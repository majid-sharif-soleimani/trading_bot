from decimal import Decimal as D
from pathlib import Path

import pytest

from tradingbot.risk import RiskConfig, RiskConfigError, load_risk_config

ROOT = Path(__file__).resolve().parents[2]

BASE = {
    "trader_max_drawdown": "0.20",
    "system_max_drawdown": "0.15",
    "max_symbol_weight": "1.0",
    "max_symbol_capital_share": "0.40",
    "max_cost_share": "0.005",
}


def write(tmp_path: Path, extra: str = "", **over: str) -> Path:
    fields = {**BASE, **over}
    body = "".join(f"  {k}: {v}\n" for k, v in fields.items() if v != "-")
    p = tmp_path / "r.yaml"
    p.write_text("risk:\n" + body + extra, encoding="utf-8")
    return p


def fails(path: Path, match: str) -> None:
    with pytest.raises(RiskConfigError, match=match) as ei:
        load_risk_config(path)
    msg = str(ei.value)
    assert msg.startswith("r.yaml: ")
    assert str(path.parent) not in msg


def test_real_file_loads() -> None:
    cfg = load_risk_config(ROOT / "config" / "risk.yaml")
    assert cfg.trader_max_drawdown == D("0.20")
    assert cfg.system_max_drawdown == D("0.15")
    assert cfg.max_symbol_weight == D(1)
    assert cfg.max_symbol_capital_share == D("0.40")
    assert cfg.symbol_weight_caps == {s: D("0.25") for s in ("INVE-B", "VOLV-B", "HM-B", "SEB-A")}
    assert cfg.max_cost_share == D("0.005")
    assert cfg.max_order_share == D("0.5")


def test_valid_file_and_default_order_share(tmp_path: Path) -> None:
    cfg = load_risk_config(write(tmp_path, "  symbol_weight_caps: {ABC: 0.000001}\n"))
    assert isinstance(cfg, RiskConfig)
    assert cfg.max_order_share == D("0.5")
    assert cfg.symbol_weight_caps == {"ABC": D("0.000001")}
    assert all(isinstance(v, D) for v in (cfg.max_cost_share, cfg.max_symbol_weight))


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("max_symbol_weight", "true", "max_symbol_weight: use a decimal"),
        ("trader_max_drawdown", "1.0000001", r"trader_max_drawdown: must be within \(0, 1\]"),
        ("system_max_drawdown", "0", r"system_max_drawdown: must be within \(0, 1\]"),
        ("max_order_share", "-0.1", r"max_order_share: must be within \(0, 1\]"),
        ("max_cost_share", "0.0000001", "max_cost_share: must have at most 6 decimal places"),
        ("max_symbol_capital_share", "-", "max_symbol_capital_share: Field required"),
        ("max_symbol_capital_share", "0", r"max_symbol_capital_share: must be within \(0, 1\]"),
        ("max_symbol_capital_share", "0.4000001", "max_symbol_capital_share: must have at most 6"),
        ("max_symbol_capital_share", "true", "max_symbol_capital_share: use a decimal"),
        ("max_cost_share", "-", "max_cost_share: Field required"),
        ("surprise", "0.1", "surprise: Extra inputs are not permitted"),
    ],
)
def test_invalid_values(tmp_path: Path, field: str, value: str, match: str) -> None:
    fails(write(tmp_path, **{field: value}), match)


def test_python_float_rejected() -> None:
    with pytest.raises(ValueError, match="not a float"):
        RiskConfig(
            trader_max_drawdown=0.25,  # type: ignore[arg-type]
            system_max_drawdown=D("0.2"),
            max_symbol_weight=D(1),
            max_symbol_capital_share=D("0.4"),
            max_cost_share=D("0.005"),
        )


def test_trailing_zeros_do_not_count_as_places(tmp_path: Path) -> None:
    assert load_risk_config(write(tmp_path, max_cost_share="0.005000000")).max_cost_share == D(
        "0.005"
    )


@pytest.mark.parametrize(
    ("caps", "match"),
    [
        ("{volv-b: 0.25}", "symbol_weight_caps.volv-b"),
        ("{ABC: 1.5}", r"symbol_weight_caps.ABC: must be within"),
        ("{ABC: 0.2, ABC: 0.3}", "duplicate key 'ABC'"),
    ],
)
def test_invalid_caps(tmp_path: Path, caps: str, match: str) -> None:
    fails(write(tmp_path, f"  symbol_weight_caps: {caps}\n"), match)


def test_missing_file_and_bad_yaml(tmp_path: Path) -> None:
    fails(tmp_path / "r.yaml", "cannot read file")
    p = tmp_path / "r.yaml"
    p.write_text("risk: [", encoding="utf-8")
    fails(p, "invalid YAML")
