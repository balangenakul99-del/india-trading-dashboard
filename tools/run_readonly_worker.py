"""Launch the Angel One reconciliation worker with interactive, read-only login.

Secrets are requested with hidden prompts on each launch and are never written
to disk, environment variables, logs, or command-line arguments. This process
does not construct an order API and cannot submit broker orders.
"""
from __future__ import annotations

import getpass
import json
import ipaddress
import socket
import sys
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))



def _local_ip() -> str:
    """Discover the selected local IPv4 interface without sending a packet."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 9))
        value = sock.getsockname()[0]
    parsed = ipaddress.ip_address(value)
    if parsed.version != 4 or parsed.is_loopback or parsed.is_unspecified:
        raise RuntimeError("Could not determine a usable local IPv4 address.")
    return str(parsed)


def _mac_address() -> str:
    value = uuid.getnode()
    octets = [(value >> shift) & 0xFF for shift in range(40, -1, -8)]
    if octets[0] & 1:
        raise RuntimeError("Could not determine a stable local MAC address.")
    return ":".join(f"{part:02x}" for part in octets)


def _angel_login(*, transport, api_key: str, client_code: str, mpin: str,
                 totp: str, local_ip: str, public_ip: str, mac_address: str):
    headers = {
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-PrivateKey": api_key,
        "X-ClientCode": client_code,
        "X-ClientLocalIP": local_ip,
        "X-ClientPublicIP": public_ip,
        "X-MACAddress": mac_address,
    }
    response = transport.post_authentication(
        {"clientcode": client_code, "password": mpin, "totp": totp},
        headers,
    )
    if int(getattr(response, "status", 0)) != 200:
        raise RuntimeError("Angel One authentication endpoint did not return HTTP 200.")
    try:
        payload = json.loads(response.data.decode("utf-8"))
    except (AttributeError, UnicodeError, ValueError) as exc:
        raise RuntimeError("Angel One returned an invalid authentication response.") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or payload.get("status") is not True:
        raise RuntimeError("Angel One authentication was rejected.")
    jwt = str(data.get("jwtToken", "")).strip()
    if not jwt:
        raise RuntimeError("Angel One login response did not contain a session token.")
    return jwt


def main() -> int:
    if sys.platform != "win32":
        print("This worker is restricted to the local Windows application.")
        return 2

    print("Angel One read-only reconciliation worker")
    print("Credentials are used for this process only and are not saved.")
    api_key = getpass.getpass("Angel One SmartAPI key: ").strip()
    client_code = input("Angel One client code: ").strip()
    mpin = getpass.getpass("Angel One MPIN: ").strip()
    totp = getpass.getpass("Current 6-digit TOTP: ").strip()
    proxy_token = getpass.getpass("ZeroIP proxy bearer token: ").strip()
    proxy_ipv6 = input("Registered ZeroIP IPv6 address: ").strip()

    if not all((api_key, client_code, mpin, proxy_token, proxy_ipv6)):
        print("Missing required credentials or proxy configuration.")
        return 2
    if len(totp) != 6 or not totp.isdigit():
        print("TOTP must be the current six-digit code.")
        return 2

    try:
        from backend.angel_account_api import AngelOneAccountAPI
        from backend.angel_order_api import AngelOneSession
        from backend.execution_runtime import create_angel_one_execution_worker
        from backend.live_execution import LiveExecutionCoordinator
        from backend.local_execution_store import open_local_execution_ledger
        from backend.worker_process import run_worker_process
        from backend.zeroip_proxy import ZeroIPConfig, ZeroIPOrderTransport

        config = ZeroIPConfig(
            bearer_token=proxy_token,
            ipv6_address=proxy_ipv6,
        )
        transport = ZeroIPOrderTransport(config)
        egress = transport.verify_egress_ipv6()
        if not egress["matches_configured"]:
            raise RuntimeError("ZeroIP egress does not match the registered IPv6 address.")

        local_ip = _local_ip()
        mac = _mac_address()
        public_ip = str(ipaddress.ip_address(egress["observed_ipv6"]))
        jwt = _angel_login(
            transport=transport,
            api_key=api_key,
            client_code=client_code,
            mpin=mpin,
            totp=totp,
            local_ip=local_ip,
            public_ip=public_ip,
            mac_address=mac,
        )
        session = AngelOneSession(
            api_key=api_key,
            client_code=client_code,
            jwt_token=jwt,
            client_local_ip=local_ip,
            client_public_ip=public_ip,
            mac_address=mac,
        )
        account_api = AngelOneAccountAPI(session=session, transport=transport)
        ledger = open_local_execution_ledger(client_code)

        # order_api is intentionally None. Reconciliation only uses account_api.
        coordinator = LiveExecutionCoordinator(
            ledger=ledger,
            order_api=None,
            account_api=account_api,
        )
        worker = create_angel_one_execution_worker(
            ledger=ledger,
            coordinator=coordinator,
        )

        def show_status(status: dict) -> None:
            print(
                "Worker state={state} | kill_switch={kill} | "
                "unresolved={unresolved} | can_submit_orders={submit}".format(
                    state=status["state"],
                    kill=status["kill_switch_active"],
                    unresolved=status["unresolved_intents"],
                    submit=status["can_submit_orders"],
                ),
                flush=True,
            )

        print("Authenticated. Starting read-only reconciliation; no order API is configured.")
        return run_worker_process(
            worker,
            poll_interval_seconds=5.0,
            on_status=show_status,
        )
    except KeyboardInterrupt:
        print("\nWorker interrupted; the supervisor will release its lock.")
        return 130
    except Exception as exc:
        # Avoid printing request objects, headers, response bodies, or secrets.
        print(f"Worker startup/reconciliation failed ({type(exc).__name__}).")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
