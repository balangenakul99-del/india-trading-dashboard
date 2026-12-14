"""Local Angel One SmartAPI login + read-only WebSocket smoke test."""
from __future__ import annotations
import getpass, socket, uuid
from pathlib import Path
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
import pyotp
import requests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.angel_websocket import AngelOneWebSocketClient, MODE_LTP

IST = ZoneInfo("Asia/Kolkata")
LOGIN_URL = "https://apiconnect.angelone.in/rest/auth/angelbroking/user/v1/loginByPassword"

def local_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 80))
        return sock.getsockname()[0]
    finally:
        sock.close()

def public_ip(session):
    import ipaddress
    response = session.get("https://api.ipify.org", timeout=8)
    response.raise_for_status()
    value = response.text.strip()
    if not ipaddress.ip_address(value).is_global:
        raise ValueError("Public IP lookup did not return a globally routable address.")
    return value

def login(session, api_key, client_code, pin, totp_secret):
    totp = pyotp.TOTP(totp_secret.replace(" ", "")).now()
    mac = ":".join(f"{(uuid.getnode() >> shift) & 0xff:02x}" for shift in range(40, -1, -8))
    headers = {
        "Content-Type": "application/json", "Accept": "application/json",
        "X-UserType": "USER", "X-SourceID": "WEB",
        "X-ClientLocalIP": local_ip(), "X-ClientPublicIP": public_ip(session),
        "X-MACAddress": mac, "X-PrivateKey": api_key,
    }
    response = session.post(LOGIN_URL, headers=headers,
        json={"clientcode": client_code, "password": pin, "totp": totp}, timeout=15)
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") is not True:
        code = str(payload.get("errorcode", "unknown"))[:40]
        message = str(payload.get("message", "Login rejected."))[:180]
        raise RuntimeError(f"Angel One login rejected ({code}): {message}")
    data = payload.get("data") or {}
    if not data.get("jwtToken") or not data.get("feedToken"):
        raise RuntimeError("Login response lacks expected JWT/feed token fields.")
    return str(data["jwtToken"]), str(data["feedToken"])

def main():
    print("=" * 62)
    print("INDIA TRADING DESK — ANGEL ONE LIVE FEED TEST")
    print("READ-ONLY: no orders, modifications, cancellations or GTT")
    print("Credentials/tokens are not displayed or saved.")
    print("=" * 62)
    api_key = getpass.getpass("SmartAPI API key: ").strip()
    client_code = input("Angel One client code: ").strip()
    pin = getpass.getpass("Angel One PIN: ").strip()
    totp_secret = getpass.getpass("Authenticator TOTP secret (QR setup key): ").strip()
    if not all((api_key, client_code, pin, totp_secret)):
        print("All four values are required.")
        return 2
    token = input("NSE index token [99926000 = NIFTY 50]: ").strip() or "99926000"
    if not token.isdigit():
        print("Instrument token must contain digits only.")
        return 2
    session = requests.Session()
    session.headers["User-Agent"] = "IndiaTradingDesk-ReadOnlyFeedTest/1.0"
    client = None
    try:
        print("\n[1/3] Checking public IP and authenticating...")
        jwt_token, feed_token = login(session, api_key, client_code, pin, totp_secret)
        print("[OK] Login succeeded. Session tokens remain hidden in memory.")
        ticks = {"count": 0, "fresh": 0, "stale": 0, "future": 0}
        def on_tick(tick):
            ticks["count"] += 1
            stamp = tick["exchange_timestamp"]
            age = (datetime.now(IST) - datetime.fromisoformat(stamp)).total_seconds()
            if age < -2:
                ticks["future"] += 1
                freshness = "FUTURE/REJECTED"
            elif age > 30:
                ticks["stale"] += 1
                freshness = "STALE/REJECTED"
            else:
                ticks["fresh"] += 1
                freshness = "FRESH"
            print(f"[TICK {ticks['count']}] {tick['exchange']} token={tick['instrument_token']} "
                  f"LTP=₹{tick['ltp']:.2f} exchange_time={stamp} "
                  f"received={tick['received_at']} age={age:.1f}s status={freshness}")
        def on_status(status, detail=None):
            if status in ("connecting", "connected", "closed", "error", "stopped", "control"):
                print(f"[WS] {status}: {(detail or '')[:160]}")
        print("\n[2/3] Opening read-only WebSocket; test window is 45 seconds...")
        client = AngelOneWebSocketClient(api_key=api_key, client_code=client_code,
            jwt_token=jwt_token, feed_token=feed_token,
            token_groups=[{"exchangeType": 1, "tokens": [token]}],
            mode=MODE_LTP, on_tick=on_tick, on_status=on_status)
        import threading
        timer = threading.Timer(45, client.close)
        timer.daemon = True
        timer.start()
        try:
            client.run_forever()
        except KeyboardInterrupt:
            print("\nDisconnect requested.")
            client.close()
        finally:
            timer.cancel()
        print("\n[3/3] Result")
        if ticks["fresh"]:
            print(f"[PASS] Received {ticks['fresh']} fresh tick(s); {ticks['stale']} stale and "
                  f"{ticks['future']} future-dated tick(s) rejected.")
            print("This verifies only this session and selected instrument.")
            return 0
        if ticks["stale"] or ticks["future"]:
            print(f"[FAIL] WebSocket delivered {ticks['count']} tick(s), but none passed freshness "
                  f"checks ({ticks['stale']} stale, {ticks['future']} future-dated).")
            print("Do not use these prices for trading. Retry during NSE market hours.")
            return 1
        print("[INCOMPLETE] Login worked, but no ticks arrived in 45 seconds.")
        print("Run during NSE market hours and verify token/exchange and SmartAPI market-data access.")
        print("Login success alone does not prove streaming works.")
        return 1
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        print(f"[ERROR] API HTTP error (status {status}); check SmartAPI credentials, TOTP and policy.")
        return 2
    except requests.RequestException as exc:
        print(f"[ERROR] Network request failed: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        print(f"[ERROR] {type(exc).__name__}: {str(exc)[:220]}")
        return 2
    finally:
        if client is not None:
            client.close()
        session.close()

if __name__ == "__main__":
    raise SystemExit(main())
