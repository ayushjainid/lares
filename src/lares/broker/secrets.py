"""Secrets live in the macOS Keychain (via `keyring`). The `env` backend is for dev/tests only."""

from __future__ import annotations

import os

from ..config import Settings

SERVICE = "lares"
SPLITWISE_API_KEY = "splitwise_api_key"
APPROVAL_TOTP = "approval_totp_secret"


def get_secret(settings: Settings, name: str) -> str | None:
    if settings.secret_backend == "env":  # noqa: S105 (backend name)
        return os.environ.get(f"LARES_SECRET_{name.upper()}")
    if settings.secret_backend != "keychain":  # noqa: S105 (backend name)
        raise RuntimeError(f"Unknown secret backend {settings.secret_backend!r}")
    import keyring

    return keyring.get_password(SERVICE, name)


def set_secret(settings: Settings, name: str, value: str) -> None:
    if settings.secret_backend != "keychain":  # noqa: S105 (backend name)
        raise RuntimeError("Secrets can only be stored with the keychain backend; for dev set LARES_SECRET_* env vars.")
    import keyring

    keyring.set_password(SERVICE, name, value)


def delete_secret(settings: Settings, name: str) -> bool:
    """Remove a stored secret; False if there was none."""
    if settings.secret_backend != "keychain":  # noqa: S105 (backend name)
        raise RuntimeError("Secrets can only be removed with the keychain backend.")
    import keyring
    from keyring.errors import PasswordDeleteError

    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        return False
    return True
