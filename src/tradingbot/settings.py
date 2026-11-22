"""Typed application settings."""

import ipaddress
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

_STRICT = ConfigDict(extra="forbid")


class DatabaseSettings(BaseModel):
    """Database connection parts. The password is deliberately not here."""

    model_config = _STRICT
    host: str = "127.0.0.1"
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = "tradingbot"
    user: str = "tradingbot"


class IbkrSettings(BaseModel):
    model_config = _STRICT
    host: str = "127.0.0.1"
    port: int = Field(default=7497, ge=1, le=65535)
    client_id: int = Field(default=1, ge=0)


class DashboardSettings(BaseModel):
    model_config = _STRICT
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, v: str) -> str:
        if v == "localhost":
            return v
        try:
            addr = ipaddress.ip_address(v)
        except ValueError:
            raise ValueError("dashboard host must be localhost or a loopback IP") from None
        if not addr.is_loopback:
            raise ValueError("dashboard host must be a loopback address")
        return v


class AppSettings(BaseSettings):
    """Defaults < config/settings.yaml < .env < TRADINGBOT_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="TRADINGBOT_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    environment: Literal["dev", "paper", "live"] = "dev"
    base_currency: str = "SEK"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database: DatabaseSettings = DatabaseSettings()
    ibkr: IbkrSettings = IbkrSettings()
    dashboard: DashboardSettings = DashboardSettings()
    # Optional: normally read from the keyring; may be provided via .env.
    db_password: SecretStr | None = None


def load_settings(path: Path, env_file: Path | None = None) -> AppSettings:
    """Load settings from an explicit YAML path, overridden by .env and environment."""

    class _Loaded(AppSettings):
        model_config = SettingsConfigDict(yaml_file=str(path), env_file=env_file)

        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            return (
                init_settings,
                env_settings,
                dotenv_settings,
                YamlConfigSettingsSource(settings_cls),
            )

    if not path.is_file():
        raise FileNotFoundError(f"settings file not found: {path.name}")
    return _Loaded()
