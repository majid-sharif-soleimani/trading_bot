"""Database foundation: declarative base, URL construction and engine factory."""

from sqlalchemy import URL, Engine, MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase

from tradingbot.keyring_store import get_secret
from tradingbot.settings import AppSettings

DB_PASSWORD_SECRET = "db_password"

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def resolve_password(settings: AppSettings) -> str:
    """Password from settings (.env/environment) if given, else from the OS keyring."""
    if settings.db_password is not None:
        return settings.db_password.get_secret_value()
    return get_secret(DB_PASSWORD_SECRET)


def database_url(settings: AppSettings, password: str) -> URL:
    db = settings.database
    return URL.create(
        "postgresql+psycopg",
        username=db.user,
        password=password,
        host=db.host,
        port=db.port,
        database=db.name,
    )


def make_engine(url: URL | str) -> Engine:
    """Create an engine. Never log the URL without hide_password."""
    return create_engine(url, pool_pre_ping=True)
