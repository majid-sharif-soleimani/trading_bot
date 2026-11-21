import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, make_url

from tradingbot.db import make_engine

TEST_DB_ENV = "TRADINGBOT_TEST_DATABASE_URL"


@pytest.fixture
def test_database_url() -> str:
    url = os.environ.get(TEST_DB_ENV)
    if not url:
        pytest.skip(f"{TEST_DB_ENV} not set")
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        pytest.skip(f"{TEST_DB_ENV} must point at a database whose name ends in '_test'")
    return url


@pytest.fixture
def db_engine(test_database_url: str) -> Iterator[Engine]:
    engine = make_engine(test_database_url)
    try:
        yield engine
    finally:
        engine.dispose()
