"""Secret storage in the OS keyring. Secret values are never logged."""

import keyring
from keyring.errors import KeyringError

SERVICE_NAME = "tradingbot"


class SecretError(Exception):
    """Raised when a secret is missing or cannot be accessed."""


def get_secret(name: str) -> str:
    try:
        value = keyring.get_password(SERVICE_NAME, name)
    except KeyringError as exc:
        raise SecretError(f"keyring unavailable while reading secret '{name}'") from exc
    if value is None:
        raise SecretError(f"secret '{name}' not found in keyring service '{SERVICE_NAME}'")
    return value


def set_secret(name: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE_NAME, name, value)
    except KeyringError as exc:
        raise SecretError(f"keyring unavailable while storing secret '{name}'") from exc
