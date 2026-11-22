"""Typed application settings and trader configuration."""

import ipaddress
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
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


class TraderConfig(BaseModel):
    model_config = _STRICT
    id: str = Field(min_length=1)
    strategy: str
    params: dict[str, Any] = dict()
    universe: list[str]
    schedule: Literal["daily", "weekly", "monthly"]
    budget_share: Decimal = Field(gt=Decimal(0), le=Decimal(1))
    approval: Literal["auto", "manual"]
    account: str
    enabled: bool


class TradersFile(BaseModel):
    model_config = _STRICT
    traders: list[TraderConfig]

    @model_validator(mode="after")
    def _check(self) -> "TradersFile":
        ids = [t.id for t in self.traders]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate trader ids: {dupes}")
        total = sum((t.budget_share for t in self.traders if t.enabled), Decimal(0))
        if total > 1:
            raise ValueError(f"budget_share of enabled traders sums to {total}, above 1")
        return self


def decimal_yaml_loader() -> type[yaml.SafeLoader]:
    """SafeLoader that parses YAML floats as Decimal from their source text."""

    class _Loader(yaml.SafeLoader):
        pass

    def construct(loader: yaml.SafeLoader, node: yaml.Node) -> Decimal:
        assert isinstance(node, yaml.ScalarNode)
        return Decimal(str(node.value).replace("_", ""))

    construct_fn: Callable[[yaml.SafeLoader, yaml.Node], Decimal] = construct
    _Loader.add_constructor("tag:yaml.org,2002:float", construct_fn)
    return _Loader


def load_traders(path: Path) -> TradersFile:
    """Load and validate a traders YAML file; floats are parsed as exact Decimals."""
    with path.open(encoding="utf-8") as fh:
        data = yaml.load(fh, Loader=decimal_yaml_loader())
    return TradersFile.model_validate(data or {})
