"""Alembic environment. The URL comes from TRADINGBOT_DATABASE_URL or settings + password."""

import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine

from tradingbot.data import tables  # noqa: F401  (registers tables on Base.metadata)
from tradingbot.db import Base, database_url, resolve_password
from tradingbot.ledger import tables as ledger_tables  # noqa: F401
from tradingbot.risk import tables as risk_tables  # noqa: F401
from tradingbot.settings import AppSettings, load_settings

target_metadata = Base.metadata
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _url() -> str:
    explicit = os.environ.get("TRADINGBOT_DATABASE_URL")
    if explicit:
        return explicit
    path = _REPO_ROOT / "config" / "settings.yaml"
    settings = load_settings(path) if path.is_file() else AppSettings()
    url = database_url(settings, resolve_password(settings))
    return url.render_as_string(hide_password=False)


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url())
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
