"""Secure, OS-backed storage for broker and proxy credentials.

Secrets are stored only through a native operating-system keyring backend.
No plaintext file, SQLite row, environment variable, or session token is persisted.
"""
from __future__ import annotations

import json
import sys

SERVICE_NAME = "india-trading-desk.angel-one"
WORKER_SERVICE_NAME = "india-trading-desk.readonly-worker"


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
    if sys.platform == "win32":
        try:
            from keyring.backends.Windows import WinVaultKeyring
        except ImportError as exc:
            raise CredentialStoreUnavailable(
                "Windows Credential Manager support is unavailable; refusing non-native storage."
            ) from exc
        if not isinstance(backend, WinVaultKeyring):
            raise CredentialStoreUnavailable(
                "The active keyring is not Windows Credential Manager; refusing alternate storage."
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
    if not isinstance(data, dict) or any(not str(data.get(k, "")).strip() for k in required):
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


def save_worker_proxy_credentials(client_code: str, proxy_token: str, ipv6_address: str) -> None:
    import ipaddress

    account = str(client_code or "").strip()
    token = str(proxy_token or "").strip()
    if not account or not token:
        raise ValueError("Client code and ZeroIP proxy token are required.")
    try:
        address = ipaddress.ip_address(str(ipv6_address).strip())
    except ValueError as exc:
        raise ValueError("Registered ZeroIP address must be a valid IPv6 address.") from exc
    if address.version != 6 or address.is_unspecified or address.is_loopback:
        raise ValueError("Registered ZeroIP address must be a usable IPv6 address.")
    keyring = _keyring_module()
    keyring.set_password(
        WORKER_SERVICE_NAME,
        account,
        json.dumps({"client_code": account, "proxy_token": token, "ipv6_address": str(address)}),
    )


def load_worker_proxy_credentials(client_code: str) -> dict | None:
    account = str(client_code or "").strip()
    if not account:
        raise ValueError("Client code is required to identify the worker configuration.")
    raw = _keyring_module().get_password(WORKER_SERVICE_NAME, account)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        save_check = {
            "client_code": str(data["client_code"]).strip(),
            "proxy_token": str(data["proxy_token"]).strip(),
            "ipv6_address": str(data["ipv6_address"]).strip(),
        }
        import ipaddress
        parsed = ipaddress.ip_address(save_check["ipv6_address"])
        if (save_check["client_code"] != account or not save_check["proxy_token"]
                or parsed.version != 6 or parsed.is_unspecified or parsed.is_loopback):
            raise ValueError
        return save_check
    except (KeyError, TypeError, ValueError) as exc:
        raise CredentialStoreUnavailable("Saved worker proxy configuration is invalid; configure it again.") from exc


def delete_worker_proxy_credentials(client_code: str) -> None:
    account = str(client_code or "").strip()
    if not account:
        raise ValueError("Client code is required to identify the worker configuration.")
    keyring = _keyring_module()
    try:
        keyring.delete_password(WORKER_SERVICE_NAME, account)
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
