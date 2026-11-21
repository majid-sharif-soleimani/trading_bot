"""Smoke test: the package and all subpackages import."""

import importlib

import pytest

MODULES = [
    "tradingbot",
    "tradingbot.domain",
    "tradingbot.data",
    "tradingbot.strategies",
    "tradingbot.traders",
    "tradingbot.coordinator",
    "tradingbot.risk",
    "tradingbot.execution",
    "tradingbot.brokers",
    "tradingbot.ledger",
    "tradingbot.backtest",
    "tradingbot.metrics",
    "tradingbot.dashboard",
]


@pytest.mark.parametrize("name", MODULES)
def test_import(name: str) -> None:
    assert importlib.import_module(name) is not None


def test_version() -> None:
    import tradingbot

    assert tradingbot.__version__
