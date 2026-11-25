from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from tradingbot.traders.config import (
    Allocation,
    TraderConfig,
    TraderConfigError,
    TradersFile,
    budget_share_on,
    load_traders,
)

ROOT = Path(__file__).resolve().parents[1]


def trader(
    id_: str = "a",
    share: str | None = "0.4",
    *,
    allocs: str | None = None,
    enabled: bool = True,
    strategy: str = "buy_and_hold",
    params: str = "{}",
    universe: str = "[A, B]",
    extra: str = "",
) -> str:
    budget = f"    budget_share: {share}\n" if share is not None else ""
    if allocs:
        budget += f"    allocations: {allocs}\n"
    return (
        f"  - id: {id_}\n    strategy: {strategy}\n    params: {params}\n"
        f"    universe: {universe}\n    schedule: daily\n{budget}"
        f"    approval: auto\n    account: acc\n    enabled: {str(enabled).lower()}\n{extra}"
    )


def load(tmp_path: Path, *traders: str, known: set[str] | None = None) -> TradersFile:
    p = tmp_path / "t.yaml"
    p.write_text("traders:\n" + "".join(traders), encoding="utf-8")
    return load_traders(p, known)


def fails(tmp_path: Path, *traders: str, match: str, known: set[str] | None = None) -> None:
    with pytest.raises(TraderConfigError, match=match) as ei:
        load(tmp_path, *traders, known=known)
    assert str(tmp_path) not in str(ei.value)
    assert "t.yaml" in str(ei.value)


def test_real_file_loads() -> None:
    assert load_traders(ROOT / "config" / "traders.yaml").traders == []


def test_both_forms_and_resolution(tmp_path: Path) -> None:
    f = load(
        tmp_path,
        trader("a", "0.5"),
        trader(
            "b",
            None,
            allocs="[{from: 2024-01-01, budget_share: 0.3}, "
            "{from: 2025-01-01, budget_share: 0.5}, {from: 2026-01-01, budget_share: 0}]",
        ),
    )
    b = f.traders[1]
    assert budget_share_on(b, date(2023, 12, 31)) == 0
    assert budget_share_on(b, date(2024, 1, 1)) == Decimal("0.3")
    assert budget_share_on(b, date(2025, 6, 1)) == Decimal("0.5")
    assert budget_share_on(b, date(2026, 1, 1)) == 0
    assert [(t.id, s) for t, s in f.active_on(date(2023, 1, 1))] == [("a", Decimal("0.5"))]
    assert [(t.id, s) for t, s in f.active_on(date(2024, 1, 1))] == [
        ("a", Decimal("0.5")),
        ("b", Decimal("0.3")),
    ]
    assert [t.id for t, _ in f.active_on(date(2026, 1, 1))] == ["a"]  # b paused


def test_disabled_excluded_from_sum_and_active(tmp_path: Path) -> None:
    f = load(tmp_path, trader("a", "0.6"), trader("b", "0.5", enabled=False))
    assert [t.id for t, _ in f.active_on(date(2025, 1, 1))] == ["a"]


def test_decimal_exact(tmp_path: Path) -> None:
    f = load(tmp_path, trader("a", "0.123456"))
    assert f.traders[0].budget_share == Decimal("0.123456")


def test_neither_and_both(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", None), match=r"trader 'a'.*exactly one of")
    one = "[{from: 2024-01-01, budget_share: 0.1}]"
    fails(tmp_path, trader("a", "0.1", allocs=one), match="exactly one of")


@pytest.mark.parametrize(
    "allocs,msg",
    [
        (
            "[{from: 2025-01-01, budget_share: 0.1}, {from: 2024-01-01, budget_share: 0.1}]",
            "ascending",
        ),
        (
            "[{from: 2025-01-01, budget_share: 0.1}, {from: 2025-01-01, budget_share: 0.2}]",
            "duplicate",
        ),
        ("[{from: 2025-01-01, budget_share: -0.1}]", "within"),
        ("[{from: 2025-01-01, budget_share: 1.1}]", "within"),
        ("[{from: 2025-01-01, budget_share: 0.1234567}]", "6 decimal"),
        ("[]", "empty"),
    ],
)
def test_bad_allocations(tmp_path: Path, allocs: str, msg: str) -> None:
    fails(tmp_path, trader("a", None, allocs=allocs), match=f"trader 'a'.*{msg}")


@pytest.mark.parametrize(
    "share,msg", [("-0.2", "within"), ("1.1", "within"), ("0.1234567", "6 decimal")]
)
def test_bad_share(tmp_path: Path, share: str, msg: str) -> None:
    fails(tmp_path, trader("a", share), match=f"trader 'a'.*budget_share.*{msg}")


def test_sum_over_one_at_later_change_point(tmp_path: Path) -> None:
    b = trader(
        "b",
        None,
        allocs="[{from: 2024-01-01, budget_share: 0.3}, {from: 2025-01-01, budget_share: 0.6}]",
    )
    fails(tmp_path, trader("a", "0.5"), b, match=r"sums to 1\.1 on 2025-01-01")


def test_sum_over_one_fixed(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", "0.6"), trader("b", "0.5"), match="above 1")


def test_duplicate_ids(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", "0.1"), trader("a", "0.2"), match=r"duplicate trader ids: \['a'\]")


@pytest.mark.parametrize("bad", ["A", "-a", "a b", "x" * 33, "unallocated", "system"])
def test_bad_id(tmp_path: Path, bad: str) -> None:
    fails(tmp_path, trader(f"'{bad}'"), match=r"trader '.*': id: ")


def test_unknown_strategy_and_bad_params(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", strategy="nope"), match=r"trader 'a'.*unknown strategy")
    fails(
        tmp_path,
        trader("m", strategy="momentum", params="{lookback: 126, skip: 0, top_n: 0}"),
        match=r"trader 'm'.*top_n",
    )


def test_universe_rules(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", universe="[]"), match=r"trader 'a'.*empty")
    fails(tmp_path, trader("a", universe="[A, A]"), match=r"trader 'a'.*duplicate symbols")
    fails(tmp_path, trader("a", universe="[abc]"), match=r"trader 'a'.*invalid symbols")


def test_unknown_symbols(tmp_path: Path) -> None:
    load(tmp_path, trader("a"), known={"A", "B"})
    fails(tmp_path, trader("a"), known={"A"}, match=r"trader 'a'.*unknown symbols \['B'\]")


def test_extra_key(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", extra="    color: red\n"), match=r"trader 'a'.*color")


def test_missing_file_and_bad_yaml(tmp_path: Path) -> None:
    with pytest.raises(TraderConfigError, match=r"nope\.yaml: file not found") as ei:
        load_traders(tmp_path / "nope.yaml")
    assert str(tmp_path) not in str(ei.value)
    bad = tmp_path / "bad.yaml"
    bad.write_text("traders: [\n", encoding="utf-8")
    with pytest.raises(TraderConfigError, match=r"bad\.yaml: invalid YAML"):
        load_traders(bad)


def alloc(*pairs: tuple[str, str]) -> str:
    return "[" + ", ".join(f"{{from: {d}, budget_share: {v}}}" for d, v in pairs) + "]"


def test_sum_exactly_one_ok(tmp_path: Path) -> None:
    b = trader("b", None, allocs=alloc(("2025-01-01", "0.5")))
    load(tmp_path, trader("a", "0.5"), b)


def test_all_zero_allocations_valid(tmp_path: Path) -> None:
    f = load(tmp_path, trader("a", None, allocs=alloc(("2025-01-01", "0"))))
    assert f.active_on(date(2030, 1, 1)) == []
    assert [(t.id, s) for t, s in f.traders_on(date(2030, 1, 1))] == [("a", 0)]


def test_disabled_change_point_ignored(tmp_path: Path) -> None:
    b = trader("b", None, allocs=alloc(("2025-01-01", "0.9")), enabled=False)
    f = load(tmp_path, trader("a", "0.5"), b)
    assert [t.id for t, _ in f.traders_on(date(2026, 1, 1))] == ["a"]


def test_enabled_and_disabled_at_change_point(tmp_path: Path) -> None:
    b = trader("b", None, allocs=alloc(("2025-01-01", "0.4")))
    c = trader("c", None, allocs=alloc(("2025-01-01", "0.9")), enabled=False)
    load(tmp_path, trader("a", "0.5"), b, c)


def test_active_on_day_before_change(tmp_path: Path) -> None:
    b = trader("b", None, allocs=alloc(("2025-01-01", "0.3")))
    f = load(tmp_path, b)
    assert f.active_on(date(2024, 12, 31)) == []
    assert len(f.active_on(date(2025, 1, 1))) == 1


def test_traders_on_includes_zero_share(tmp_path: Path) -> None:
    b = trader("b", None, allocs=alloc(("2024-01-01", "0.3"), ("2025-01-01", "0")))
    f = load(tmp_path, b)
    assert [(t.id, s) for t, s in f.traders_on(date(2025, 1, 1))] == [("b", 0)]


def test_share_precision_boundaries(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", "1e-7"), match=r"budget_share.*(6 decimal|decimal)")
    f = load(tmp_path, trader("a", "0.1000000"))
    assert f.traders[0].budget_share == Decimal("0.1")


def test_float_and_bool_shares_rejected() -> None:
    with pytest.raises(ValidationError, match="not a float"):
        Allocation.model_validate({"from": date(2025, 1, 1), "budget_share": 0.1})
    base = {
        "id": "a",
        "strategy": "buy_and_hold",
        "universe": ["A"],
        "schedule": "daily",
        "approval": "auto",
        "account": "x",
        "enabled": True,
    }
    with pytest.raises(ValidationError, match="not a float"):
        TraderConfig.model_validate({**base, "budget_share": 0.1})
    with pytest.raises(ValidationError, match="not a float"):
        TraderConfig.model_validate({**base, "budget_share": True})
    assert TraderConfig.model_validate({**base, "budget_share": "0.1"}).budget_share == Decimal(
        "0.1"
    )


def test_from_underscore_key_rejected(tmp_path: Path) -> None:
    a = "[{from_: 2025-01-01, budget_share: 0.1}]"
    fails(tmp_path, trader("a", None, allocs=a), match=r"trader 'a'.*from_")


def test_field_names_in_errors(tmp_path: Path) -> None:
    fails(tmp_path, trader("a", universe="[]"), match=r"trader 'a': universe: must not be empty")
    a = alloc(("2025-01-01", "0.1"), ("2024-01-01", "0.1"))
    fails(tmp_path, trader("a", None, allocs=a), match=r"trader 'a': allocations: from dates")


@pytest.mark.parametrize("bad", [".inf", ".nan", "1:30.5"])
def test_bad_yaml_numbers(tmp_path: Path, bad: str) -> None:
    with pytest.raises(
        TraderConfigError, match=r"t\.yaml: invalid YAML.*(invalid|non-finite)"
    ) as ei:
        load(tmp_path, trader("a", bad))
    assert str(tmp_path) not in str(ei.value)


def test_yaml_error_has_no_path(tmp_path: Path) -> None:
    p = tmp_path / "bad.yaml"
    p.write_text("traders: [\n", encoding="utf-8")
    with pytest.raises(TraderConfigError) as ei:
        load_traders(p)
    assert str(tmp_path) not in str(ei.value)


def test_unreadable_and_bad_shape(tmp_path: Path) -> None:
    p = tmp_path / "bin.yaml"
    p.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(TraderConfigError, match=r"bin\.yaml: cannot read file") as ei:
        load_traders(p)
    assert str(tmp_path) not in str(ei.value)
    with pytest.raises(TraderConfigError, match="cannot read file"):
        load_traders(tmp_path)  # a directory
    for text, msg in [
        ("- a\n", "top level must be a mapping"),
        ("other: 1\n", "'traders' list"),
        ("traders: {}\n", "'traders' list"),
        ("traders:\n  - just-a-string\n", r"entries \['#0'\] must be mappings"),
    ]:
        q = tmp_path / "s.yaml"
        q.write_text(text, encoding="utf-8")
        with pytest.raises(TraderConfigError, match=msg):
            load_traders(q)


@pytest.mark.parametrize("text", ["", "traders:\n", "traders: null\n"])
def test_empty_file_or_null_traders_rejected(tmp_path: Path, text: str) -> None:
    p = tmp_path / "e.yaml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(TraderConfigError, match="'traders' list"):
        load_traders(p)
