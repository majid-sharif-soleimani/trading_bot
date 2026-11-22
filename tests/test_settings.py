from pathlib import Path

import pytest
from pydantic import ValidationError

from tradingbot.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "config" / "settings.yaml"


def write(tmp_path: Path, text: str, name: str = "s.yaml") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_real_settings_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRADINGBOT_ENVIRONMENT", raising=False)
    monkeypatch.delenv("TRADINGBOT_DB_PASSWORD", raising=False)
    s = load_settings(SETTINGS)
    assert s.environment == "dev"
    assert s.base_currency == "SEK"
    assert s.dashboard.host == "127.0.0.1"
    assert s.db_password is None


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADINGBOT_ENVIRONMENT", "paper")
    monkeypatch.setenv("TRADINGBOT_IBKR__PORT", "4002")
    s = load_settings(SETTINGS)
    assert s.environment == "paper"
    assert s.ibkr.port == 4002
    assert s.ibkr.host == "127.0.0.1"


def test_dotenv_override_and_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRADINGBOT_DB_PASSWORD", raising=False)
    monkeypatch.delenv("TRADINGBOT_LOG_LEVEL", raising=False)
    env = write(tmp_path, "TRADINGBOT_LOG_LEVEL=DEBUG\nTRADINGBOT_DB_PASSWORD=fake\n", ".env")
    s = load_settings(SETTINGS, env_file=env)
    assert s.log_level == "DEBUG"
    assert s.db_password is not None
    assert "fake" not in repr(s)


def test_bad_environment_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADINGBOT_ENVIRONMENT", "prod")
    with pytest.raises(ValidationError):
        load_settings(SETTINGS)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "example.com"])
def test_non_loopback_dashboard_rejected(tmp_path: Path, host: str) -> None:
    p = write(tmp_path, f"dashboard:\n  host: {host}\n")
    with pytest.raises(ValidationError):
        load_settings(p)


def test_extra_key_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        load_settings(write(tmp_path, "unknown_key: 1\n"))


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(tmp_path / "nope.yaml")
