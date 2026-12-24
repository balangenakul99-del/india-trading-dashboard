"""Save the ZeroIP worker token and registered IPv6 in Windows Credential Manager."""
from __future__ import annotations

import getpass
import ipaddress
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    if sys.platform != "win32":
        print("This setup utility is restricted to Windows Credential Manager.")
        return 2
    from backend.angel_credentials import (
        CredentialStoreUnavailable, load_saved_credentials, save_worker_proxy_credentials,
    )

    saved = load_saved_credentials()
    default_client = saved["client_code"] if saved else ""
    client_code = input(f"Angel One client code [{default_client}]: ").strip() or default_client
    if not client_code:
        print("Save Angel One credentials in the app first, or enter the client code linked there.")
        return 2
    if not saved or saved["client_code"] != client_code:
        print("That account is not the currently saved default account. Save/link it in the app first.")
        return 2

    token = getpass.getpass("ZeroIP proxy bearer token (hidden): ").strip()
    ipv6 = input("Registered ZeroIP IPv6 address: ").strip()
    try:
        parsed = ipaddress.ip_address(ipv6)
        if parsed.version != 6:
            raise ValueError
        save_worker_proxy_credentials(client_code, token, str(parsed))
    except (ValueError, CredentialStoreUnavailable) as exc:
        print(f"Could not save worker configuration: {exc}")
        return 2
    print("ZeroIP worker configuration saved to Windows Credential Manager.")
    print("The token will not be shown again. TOTP is generated fresh at worker launch.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
