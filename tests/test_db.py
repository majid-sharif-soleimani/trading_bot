import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text

from tradingbot.db import Base, database_url
from tradingbot.settings import AppSettings, DatabaseSettings


def test_database_url_hides_password() -> None:
    settings = AppSettings(
        database=DatabaseSettings(host="db.local", port=5433, name="x", user="u")
    )
    url = database_url(settings, "s3cret-value")
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username) == ("db.local", 5433, "x", "u")
    assert url.password == "s3cret-value"
    assert "s3cret-value" not in str(url)
    assert "s3cret-value" not in repr(url)
    assert "s3cret-value" not in url.render_as_string()


def test_naming_convention_set() -> None:
    assert Base.metadata.naming_convention["pk"] == "pk_%(table_name)s"


@pytest.mark.db
def test_select_one(db_engine: Engine) -> None:
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1


@pytest.mark.db
def test_migrations_upgrade_and_downgrade(
    db_engine: Engine, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRADINGBOT_DATABASE_URL", test_database_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    assert "alembic_version" in inspect(db_engine).get_table_names()
    command.downgrade(cfg, "base")
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM alembic_version")).scalar_one() == 0
