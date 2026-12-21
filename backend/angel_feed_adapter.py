"""Strict adapter from Angel One stream snapshots to F&O research inputs.

Only currently subscribed NSE cash index and NFO index-option ticks are accepted.
This adapter is read-only and never creates orders or infers missing contract data.
"""
from __future__ import annotations

import math

import pandas as pd

from backend.angel_stream import classify_tick_freshness

INDEX_TOKENS = {"NIFTY": "99926000", "BANKNIFTY": "99926009"}


def fresh_index_tick(ticks, underlying, *, now=None):
    """Return the fresh Angel One NSE cash index tick, or raise safely."""
    token = INDEX_TOKENS.get(str(underlying).upper())
    if token is None:
        raise ValueError("Unsupported index underlying.")
    matches = [
        tick for tick in (ticks or [])
        if int(tick.get("exchange_type", 0)) == 1
        and str(tick.get("instrument_token", "")) == token
    ]
    if not matches:
        raise ValueError(f"No Angel One index tick is available for {underlying}.")
    tick = max(matches, key=lambda item: str(item.get("received_at", "")))
    freshness, _ = classify_tick_freshness(tick, now=now)
    if freshness != "FRESH" or tick.get("exchange_time_verified") is not True:
        raise ValueError(f"Angel One {underlying} index tick is {freshness}; fresh exchange time is required.")
    price = pd.to_numeric(pd.Series([tick.get("ltp")]), errors="coerce").iloc[0]
    if pd.isna(price) or float(price) <= 0:
        raise ValueError("Angel One index tick has an invalid LTP.")
    return dict(tick)


def fresh_option_rows(master, ticks, underlying, expiry_date, *, now=None):
    """Build option-selection rows only from fresh, verified NFO option ticks.

    The instrument master must provide lot size and tick size. SmartAPI tick_size
    is retained in paise because backend.option_selection converts it to rupees.
    """
    required = {
        "name", "instrumenttype", "exch_seg", "symbol", "token",
        "expiry", "strike", "lotsize", "tick_size",
    }
    if master is None or master.empty or not required.issubset(master.columns):
        raise ValueError("Angel One instrument master is incomplete; no contract fallback is permitted.")
    expiry = pd.Timestamp(expiry_date).date()
    frame = master[
        master["name"].astype(str).str.upper().eq(str(underlying).upper())
        & master["instrumenttype"].astype(str).str.upper().eq("OPTIDX")
        & master["exch_seg"].astype(str).str.upper().eq("NFO")
    ].copy()
    frame["expiry_dt"] = pd.to_datetime(frame["expiry"], format="%d%b%Y", errors="coerce")
    frame = frame[frame["expiry_dt"].dt.date == expiry]
    frame["strike_num"] = pd.to_numeric(frame["strike"], errors="coerce") / 100.0
    frame["lot_size"] = pd.to_numeric(frame["lotsize"], errors="coerce")
    frame["tick_size"] = pd.to_numeric(frame["tick_size"], errors="coerce")
    tick_by_token = {
        str(tick.get("instrument_token", "")): tick
        for tick in (ticks or [])
        if int(tick.get("exchange_type", 0)) == 2
    }
    rows, rejected = [], []
    for _, contract in frame.iterrows():
        token = str(contract.get("token", "")).strip()
        symbol = str(contract.get("symbol", "")).strip()
        try:
            if not token.isdigit() or not symbol.endswith(("CE", "PE")):
                raise ValueError("Invalid NFO token or option symbol.")
            lot = float(contract["lot_size"])
            tick_size = float(contract["tick_size"])
            strike = float(contract["strike_num"])
            if (not math.isfinite(lot) or lot <= 0 or not lot.is_integer()
                    or not math.isfinite(tick_size) or tick_size <= 0
                    or not math.isfinite(strike) or strike <= 0):
                raise ValueError("Invalid lot size, tick size or strike in instrument master.")
            tick = tick_by_token.get(token)
            if tick is None:
                raise ValueError("No subscribed NFO WebSocket tick.")
            freshness, _ = classify_tick_freshness(tick, now=now)
            if freshness != "FRESH" or tick.get("exchange_time_verified") is not True:
                raise ValueError(f"Option exchange tick is {freshness}.")
            ltp = float(contract_price := pd.to_numeric(pd.Series([tick.get("ltp")]), errors="coerce").iloc[0])
            if pd.isna(contract_price) or ltp <= 0:
                raise ValueError("Invalid option LTP.")
            rows.append({
                "symbol": symbol,
                "token": token,
                "strike_num": strike,
                "lot_size": int(lot),
                "expiry": str(contract["expiry"]),
                "ltp": ltp,
                "quote_time": tick.get("received_at"),
                "tick_size": tick_size,
                "exchange_timestamp": tick.get("exchange_timestamp"),
                "exchange_timestamp_verified": True,
            })
        except (TypeError, ValueError, OverflowError) as exc:
            rejected.append(f"{symbol or token}: {exc}")
    if not rows:
        detail = "; ".join(rejected[:5])
        raise ValueError("No fresh verified Angel One option quotes are available." + (f" {detail}" if detail else ""))
    return pd.DataFrame(rows), rejected



def verified_contract_from_master(master, symbol, *, now=None, master_loaded_at=None):
    """Resolve one exact Angel One NFO index-option contract from its master."""
    required = {
        "name", "instrumenttype", "exch_seg", "symbol", "token",
        "expiry", "strike", "lotsize", "tick_size",
    }
    if master is None or master.empty or not required.issubset(master.columns):
        raise ValueError("Angel One instrument master is incomplete.")
    exact = master[
        master["symbol"].astype(str).str.strip().str.upper().eq(str(symbol).strip().upper())
        & master["instrumenttype"].astype(str).str.upper().eq("OPTIDX")
        & master["exch_seg"].astype(str).str.upper().eq("NFO")
    ]
    if len(exact) != 1:
        raise ValueError("The option symbol must resolve to exactly one Angel One NFO master row.")
    row = exact.iloc[0]
    underlying = str(row["name"]).strip().upper()
    contract_symbol = str(row["symbol"]).strip().upper()
    if underlying not in {"NIFTY", "BANKNIFTY"} or not contract_symbol.endswith(("CE", "PE")):
        raise ValueError("Only NIFTY/BANKNIFTY index options are supported.")
    token = str(row["token"]).strip()
    if not token.isdigit():
        raise ValueError("Angel One master token is invalid.")
    expiry_text = str(row["expiry"]).strip().upper()
    expiry = pd.to_datetime(expiry_text, format="%d%b%Y", errors="coerce")
    current = pd.Timestamp(now or pd.Timestamp.now(tz="Asia/Kolkata"))
    if current.tzinfo is None:
        raise ValueError("Angel One instrument-master timestamp must be timezone-aware.")
    current_date = current.tz_convert("Asia/Kolkata").date()
    if master_loaded_at is None:
        raise ValueError("Angel One instrument-master load time is missing.")
    loaded = pd.Timestamp(master_loaded_at)
    if loaded.tzinfo is None or current.tzinfo is None:
        raise ValueError("Angel One instrument-master timestamp must be timezone-aware.")
    master_age = (current.tz_convert("Asia/Kolkata") - loaded.tz_convert("Asia/Kolkata")).total_seconds()
    if master_age < -2 or master_age > 24 * 60 * 60:
        raise ValueError("Angel One instrument master is stale or from the future.")
    if pd.isna(expiry) or expiry.date() < current_date:
        raise ValueError("The Angel One contract expiry has passed or is invalid.")
    lot = pd.to_numeric(pd.Series([row["lotsize"]]), errors="coerce").iloc[0]
    tick_paise = pd.to_numeric(pd.Series([row["tick_size"]]), errors="coerce").iloc[0]
    strike_paise = pd.to_numeric(pd.Series([row["strike"]]), errors="coerce").iloc[0]
    if (
        pd.isna(lot) or float(lot) <= 0 or not float(lot).is_integer()
        or pd.isna(tick_paise) or float(tick_paise) <= 0
        or pd.isna(strike_paise) or float(strike_paise) <= 0
    ):
        raise ValueError("Angel One master lot, tick or strike is invalid.")
    tick_rupees = float(tick_paise) / 100.0
    if tick_rupees > 1:
        raise ValueError("Angel One master tick size is outside the supported range.")
    return {
        "symbol": contract_symbol,
        "token": token,
        "expiry": expiry_text,
        "lot_size": int(lot),
        "tick_size": tick_rupees,
        "strike": float(strike_paise) / 100.0,
        "option_type": contract_symbol[-2:],
        "source": "ANGEL_ONE_MASTER",
        "master_verified_at": current.isoformat(),
        "master_loaded_at": loaded.isoformat(),
    }
