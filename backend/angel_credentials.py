"""Secure, OS-backed storage for Angel One credentials.

Credentials are stored only through a native operating-system keyring backend.
No plaintext file, SQLite row, GitHub secret, or session token is persisted here.
"""
from __future__ import annotations

import json

SERVICE_NAME = "india-trading-desk.angel-one"


class CredentialStoreUnavailable(RuntimeError):
    """Raised when a trusted native credential vault is not available."""


def _keyring_module():
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring
    except ImportError as exc:
        raise CredentialStoreUnavailable("Install keyring to use secure credential storage.") from exc
    backend = keyring.get_keyring()
    try:
        priority = float(backend.priority)
    except Exception:
        priority = 0.0
    if isinstance(backend, FailKeyring) or priority <= 0:
        raise CredentialStoreUnavailable(
            "No secure operating-system credential vault is available. On Windows, use Windows Credential Manager."
        )
    return keyring


def save_credentials(credentials: dict) -> None:
    required = ("api_key", "client_code", "mpin", "totp_secret")
    if not isinstance(credentials, dict) or any(not str(credentials.get(k, "")).strip() for k in required):
        raise ValueError("API key, client code, MPIN and TOTP setup secret are required.")
    keyring = _keyring_module()
    payload = {key: str(credentials[key]).strip() for key in required}
    keyring.set_password(SERVICE_NAME, payload["client_code"], json.dumps(payload))
    keyring.set_password(SERVICE_NAME, "__default_account__", payload["client_code"])


def load_saved_credentials(client_code: str | None = None) -> dict | None:
    keyring = _keyring_module()
    if not client_code:
        client_code = keyring.get_password(SERVICE_NAME, "__default_account__")
    if not client_code:
        return None
    raw = keyring.get_password(SERVICE_NAME, str(client_code).strip())
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise CredentialStoreUnavailable("The saved credential record is unreadable; remove and link it again.") from exc
    required = ("api_key", "client_code", "mpin", "totp_secret")
    if any(not str(data.get(k, "")).strip() for k in required):
        raise CredentialStoreUnavailable("The saved credential record is incomplete; remove and link it again.")
    return {key: str(data[key]) for key in required}


def delete_saved_credentials(client_code: str) -> None:
    if not str(client_code or "").strip():
        raise ValueError("Client code is required to identify the saved account.")
    keyring = _keyring_module()
    try:
        keyring.delete_password(SERVICE_NAME, str(client_code).strip())
    except Exception:
        pass
    try:
        if keyring.get_password(SERVICE_NAME, "__default_account__") == str(client_code).strip():
            keyring.delete_password(SERVICE_NAME, "__default_account__")
    except Exception:
        pass


def totp_now(secret: str) -> str:
    if not str(secret or "").strip():
        raise ValueError("TOTP setup secret is required.")
    try:
        import pyotp
        return pyotp.TOTP(str(secret).replace(" ", "").upper()).now()
    except ImportError as exc:
        raise CredentialStoreUnavailable("Install pyotp to generate a fresh Angel One login code.") from exc
