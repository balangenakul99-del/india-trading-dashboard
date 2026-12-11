import io
from datetime import datetime, time
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

IST = ZoneInfo("Asia/Kolkata")
BASE_URL = "https://api.megabull.in"
INSTRUMENTS_HOST = "megabull-open.s3.us-east-1.amazonaws.com"


def get_megabull_api_key():
    """Read the key only from Streamlit Secrets; never display or log it."""
    try:
        value = st.secrets.get("MEGABULL_API_KEY", "")
    except Exception:
        value = ""
    return str(value).strip()


def _get_json(path, api_key):
    try:
        response = requests.get(
            BASE_URL + path,
            headers={"api-key": api_key, "accept": "application/json"},
            timeout=15,
        )
    except requests.RequestException:
        raise RuntimeError("Could not reach MegaBull. Check the app network and try again.")
    if response.status_code != 200:
        message = ""
        try:
            body = response.json()
            raw = body.get("message", "")
            message = "; ".join(map(str, raw)) if isinstance(raw, list) else str(raw)
        except Exception:
            message = ""
        suffix = f" — {message}" if message else ""
        raise RuntimeError(f"MegaBull returned HTTP {response.status_code}{suffix}")
    try:
        return response.json()
    except ValueError:
        raise RuntimeError("MegaBull returned an unreadable JSON response.")


@st.cache_data(ttl=300, show_spinner=False)
def get_instrument_master(api_key):
    """Fetch the latest instrument CSV through MegaBull's documented GET endpoints."""
    payload = _get_json("/api/marketwatch/instruments", api_key)
    download_url = payload.get("downloadUrl")
    parsed = urlparse(str(download_url or ""))
    if parsed.scheme != "https" or parsed.hostname != INSTRUMENTS_HOST:
        raise RuntimeError("MegaBull returned an unexpected instrument-download address.")
    try:
        response = requests.get(download_url, timeout=25)
        response.raise_for_status()
        frame = pd.read_csv(io.BytesIO(response.content), dtype=str)
    except Exception:
        raise RuntimeError("Could not download or read MegaBull's instrument CSV.")
    if frame.empty:
        raise RuntimeError("MegaBull's instrument CSV is empty.")
    frame.columns = [str(col).strip() for col in frame.columns]
    required = {"tradingSymbol", "instrumentName", "instrumentToken"}
    if not required.issubset(frame.columns):
        raise RuntimeError("MegaBull's instrument CSV is missing expected columns.")
    return frame


def get_ltp(api_key, instrument_token):
    """Read one LTP. The API response has no exchange timestamp, so record local fetch time."""
    token = str(instrument_token).strip()
    if not token or not token.isdigit():
        raise ValueError("Invalid MegaBull instrument token.")
    payload = _get_json(f"/api/marketwatch/ltp/{token}", api_key)
    try:
        ltp = float(payload.get("ltp"))
    except (TypeError, ValueError):
        raise RuntimeError(f"MegaBull returned no usable LTP for token {token}.")
    if ltp <= 0:
        raise RuntimeError(f"MegaBull returned a non-positive LTP for token {token}.")
    returned_token = str(payload.get("instrumentToken", token))
    if returned_token != token:
        raise RuntimeError(f"MegaBull returned a different instrument token for {token}.")
    return {
        "instrumentToken": token,
        "displayName": str(payload.get("displayName", "")),
        "exchange": str(payload.get("exchange", "")),
        "ltp": ltp,
        "fetched_at": datetime.now(IST).strftime("%d-%b-%Y %H:%M:%S"),
    }


def get_index_token(master, underlying):
    wanted = "NIFTY 50" if underlying == "NIFTY" else "NIFTY BANK"
    symbols = master["tradingSymbol"].fillna("").astype(str).str.upper().str.strip()
    names = master["instrumentName"].fillna("").astype(str).str.upper().str.strip()
    matches = master[(symbols == wanted) | (names == wanted)]
    if matches.empty:
        raise RuntimeError(f"{wanted} index token was not found in MegaBull's instrument CSV.")
    return str(matches.iloc[0]["instrumentToken"])


def parse_option_contracts(master, underlying):
    """Parse current index-option contracts from MegaBull's instrument CSV."""
    import re
    prefix = "NIFTY" if underlying == "NIFTY" else "BANKNIFTY"
    rows = []
    for _, row in master.iterrows():
        symbol = str(row.get("tradingSymbol", "")).strip().upper()
        name = str(row.get("instrumentName", "")).strip().upper()
        if not symbol.startswith(prefix):
            continue
        if symbol.endswith("CE"):
            option_type = "CE"
        elif symbol.endswith("PE"):
            option_type = "PE"
        else:
            continue

        # The instrument name carries the human-readable expiry and strike.
        detail = re.search(r"(\d{1,2})\s+([A-Z]{3})\s+([\d.]+)\s+(CE|PE)$", name)
        if not detail:
            continue
        day, month_text, strike_text, name_type = detail.groups()
        if name_type != option_type:
            continue

        # The two-digit year is embedded immediately after the underlying symbol.
        year_match = re.match(re.escape(prefix) + r"(\d{2})", symbol)
        if not year_match:
            continue
        year = 2000 + int(year_match.group(1))
        try:
            expiry = datetime.strptime(f"{day} {month_text} {year}", "%d %b %Y").date()
            strike = float(strike_text)
        except (ValueError, TypeError):
            continue
        now_ist = datetime.now(IST)
        if expiry < now_ist.date() or (expiry == now_ist.date() and now_ist.time() >= time(15, 30)):
            continue

        token = str(row.get("instrumentToken", "")).strip()
        if not token.isdigit():
            continue

        lot_size = None
        for col in ("lotSize", "lotsize", "marketLot", "market_lot"):
            if col in master.columns:
                try:
                    candidate = float(row.get(col))
                    if candidate > 0:
                        lot_size = int(candidate)
                        break
                except (TypeError, ValueError):
                    pass
        tick_size = None
        for col in ("tickSize", "tick_size"):
            if col in master.columns:
                try:
                    candidate = float(row.get(col))
                    if candidate > 0:
                        tick_size = candidate
                        break
                except (TypeError, ValueError):
                    pass

        rows.append({
            "symbol": symbol,
            "display_name": name,
            "token": token,
            "option_type": option_type,
            "strike_num": strike,
            "expiry_date": expiry,
            "expiry": expiry.strftime("%d%b%Y").upper(),
            "lot_size": lot_size,
            "tick_size": tick_size,
        })
    result = pd.DataFrame(rows)
    if result.empty:
        raise RuntimeError(f"No current {underlying} CE/PE contracts could be parsed from MegaBull's instrument CSV.")
    return result.sort_values(["expiry_date", "strike_num", "option_type"]).reset_index(drop=True)


def get_account_profile(api_key):
    """Read MegaBull account tier and virtual-account status without exposing identifiers."""
    payload = _get_json("/api/user/my", api_key)
    if not isinstance(payload, dict):
        raise RuntimeError("MegaBull returned an unexpected account-profile response.")
    return payload


def get_my_orders(api_key):
    """Read current user's MegaBull paper order book."""
    return _get_json("/api/order/my", api_key)


def get_my_positions(api_key):
    """Read current user's MegaBull paper positions."""
    return _get_json("/api/position/my", api_key)


def get_paper_trading_readiness(api_key):
    """Probe account, order-book and positions GET routes independently."""
    checks = {}
    for label, getter in (
        ("account", get_account_profile),
        ("orders", get_my_orders),
        ("positions", get_my_positions),
    ):
        try:
            checks[label] = {"ok": True, "payload": getter(api_key)}
        except Exception as exc:
            checks[label] = {"ok": False, "error": str(exc)}
    return checks


def place_paper_limit_order(api_key, instrument_token, quantity, limit_price):
    """Submit one explicitly requested MegaBull virtual-money LIMIT order.

    A network timeout is treated as an uncertain submission; callers must reconcile
    the order book before any retry. This function never retries automatically.
    """
    token = str(instrument_token).strip()
    if not token.isdigit():
        raise ValueError("Invalid MegaBull instrument token.")
    qty = int(quantity)
    price = float(limit_price)
    if qty <= 0 or qty > 100000:
        raise ValueError("Paper order quantity is outside the permitted safety range.")
    if not pd.notna(price) or price <= 0:
        raise ValueError("Paper order limit price must be positive.")
    payload = {
        "instrumentToken": token,
        "qty": qty,
        "type": "BUY",
        "duration": "MIS",
        "orderType": "LIMIT",
        "price": round(price, 2),
    }
    try:
        response = requests.post(
            BASE_URL + "/api/order/buysell",
            headers={"api-key": api_key, "accept": "application/json",
                     "Content-Type": "application/json"},
            json=payload,
            timeout=20,
        )
    except requests.Timeout:
        raise RuntimeError("MegaBull order submission timed out; the result is uncertain. Check the paper order book before trying again.")
    except requests.RequestException:
        raise RuntimeError("Could not confirm MegaBull order submission. Check the paper order book before trying again.")
    try:
        body = response.json()
    except ValueError:
        body = {"raw": response.text[:500]}
    if response.status_code != 200:
        message = body.get("message", "") if isinstance(body, dict) else ""
        if isinstance(message, list):
            message = "; ".join(map(str, message))
        raise RuntimeError(f"MegaBull rejected the paper order (HTTP {response.status_code}): {message or 'No error detail returned.'}")
    return {"request": payload, "response": body}
