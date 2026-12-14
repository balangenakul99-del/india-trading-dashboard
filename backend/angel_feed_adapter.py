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
    if freshness != "FRESH" or tick.get("exchange_timestamp_verified") is not True:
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
            if (not math.isfinite(lot) or lot <= 0 or not lot.is_integer()\n                    or not math.isfinite(tick_size) or tick_size <= 0\n                    or not math.isfinite(strike) or strike <= 0):
                raise ValueError("Invalid lot size, tick size or strike in instrument master.")
            tick = tick_by_token.get(token)
            if tick is None:
                raise ValueError("No subscribed NFO WebSocket tick.")
            freshness, _ = classify_tick_freshness(tick, now=now)
            if freshness != "FRESH" or tick.get("exchange_timestamp_verified") is not True:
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
