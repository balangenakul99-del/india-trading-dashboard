from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from backend.market_data import fetch_instrument_master, fetch_ltp
from backend.contract_specs import fetch_nse_lot_sizes

IST = ZoneInfo("Asia/Kolkata")
def get_megabull_api_key():
    """Read the key only from Streamlit Secrets; never display or log it."""
    try:
        value = st.secrets.get("MEGABULL_API_KEY", "")
    except Exception:
        value = ""
    return str(value).strip()


@st.cache_data(ttl=3600, show_spinner=False)
def get_nse_lot_sizes():
    """Fetch NSE's official permitted-lot-size file; cached for one hour."""
    return fetch_nse_lot_sizes()


@st.cache_data(ttl=300, show_spinner=False)
def get_instrument_master(api_key):
    """Fetch and validate MegaBull's instrument CSV through the backend adapter."""
    try:
        return fetch_instrument_master(api_key)
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc


def get_ltp(api_key, instrument_token):
    """Read a validated MegaBull LTP; local fetch time is not exchange time."""
    try:
        quote = fetch_ltp(api_key, instrument_token)
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc
    return {
        "instrumentToken": quote["instrument_token"],
        "displayName": quote["symbol"],
        "exchange": quote["exchange"],
        "ltp": quote["ltp"],
        "fetched_at": quote["fetched_at"],
        "exchange_timestamp": quote["exchange_timestamp"],
        "exchange_time_verified": quote["exchange_time_verified"],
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


