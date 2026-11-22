from decimal import Decimal
from typing import Any

import pytest
import yaml

from tradingbot.yamlio import decimal_yaml_loader


def load(text: str) -> Any:
    return yaml.load(text, Loader=decimal_yaml_loader())


def test_exact_decimal_and_underscores() -> None:
    data = load("a: 0.1\nb: 1_000.50\nc: 1.0e-7\nd: 3\n")
    assert data == {"a": Decimal("0.1"), "b": Decimal("1000.50"), "c": Decimal("1.0e-7"), "d": 3}
    assert isinstance(data["a"], Decimal)


@pytest.mark.parametrize("bad", [".inf", "-.inf", ".nan", "1:30.5"])
def test_rejects_non_finite_and_sexagesimal(bad: str) -> None:
    with pytest.raises(yaml.YAMLError):
        load(f"a: {bad}\n")
