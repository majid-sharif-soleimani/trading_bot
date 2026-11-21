from collections.abc import Iterator

import keyring
import pytest
from keyring.backend import KeyringBackend

from tradingbot.keyring_store import SERVICE_NAME, SecretError, get_secret, set_secret


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


@pytest.fixture
def backend() -> Iterator[MemoryKeyring]:
    old = keyring.get_keyring()
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    yield kr
    keyring.set_keyring(old)


def test_roundtrip(backend: MemoryKeyring) -> None:
    set_secret("db", "fake-value")
    assert get_secret("db") == "fake-value"
    assert backend.data[(SERVICE_NAME, "db")] == "fake-value"


def test_missing_raises(backend: MemoryKeyring) -> None:
    with pytest.raises(SecretError, match="missing-name"):
        get_secret("missing-name")
