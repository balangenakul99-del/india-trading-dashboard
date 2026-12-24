"""Read-only Angel One tick helpers for the live dashboard."""
from __future__ import annotations

import math

import pandas as pd

from backend.angel_stream import classify_tick_freshness

FIXED_INDEXES = {
    "NIFTY 50": (1, "99926000"),
    "BANK NIFTY": (1, "99926009"),
}


def resolve_dashboard_instruments(master, equity_symbol="RELIANCE"):
    """Resolve supported index and NSE cash-equity tokens from Angel One master."""
    indexes = dict(FIXED_INDEXES)
    if master is None or not isinstance(master, pd.DataFrame) or master.empty:
        raise ValueError("Angel One instrument master is unavailable.")
    required = {"token", "symbol", "name", "exch_seg", "instrumenttype"}
    if not required.issubset(master.columns):
        raise ValueError("Angel One instrument master is missing required columns.")

    frame = master.copy()
    for column in required:
        frame[column] = frame[column].fillna("").astype(str).str.strip()

    bse = frame[frame["exch_seg"].str.upper().eq("BSE")]
    sensex = bse[
        bse["token"].str.fullmatch(r"\d+")
        & (
            bse["symbol"].str.upper().isin({"SENSEX", "SENSEX-INDEX"})
            | (
                bse["name"].str.upper().eq("SENSEX")
                & bse["instrumenttype"].str.upper().isin({"AMXIDX", "INDEX"})
            )
        )
    ]
    if len(sensex) == 1:
        indexes["SENSEX"] = (3, str(sensex.iloc[0]["token"]))

    symbol = str(equity_symbol or "").strip().upper()
    equity = None
    if symbol:
        nse = frame[frame["exch_seg"].str.upper().eq("NSE")]
        candidates = nse[
            nse["token"].str.fullmatch(r"\d+")
            & nse["symbol"].str.upper().isin({symbol, symbol + "-EQ"})
            & (
                nse["instrumenttype"].str.upper().isin({"EQ", "EQUITY"})
                | nse["symbol"].str.upper().str.endswith("-EQ")
            )
        ]
        if len(candidates) == 1:
            row = candidates.iloc[0]
            equity = {
                "symbol": str(row["symbol"]).upper(),
                "token": str(row["token"]),
                "exchange_type": 1,
            }
        elif len(candidates) > 1:
            raise ValueError("The NSE symbol maps to multiple Angel One cash instruments.")
    return {"indexes": indexes, "equity": equity}


def latest_fresh_tick(ticks, exchange_type, token, *, now=None, max_age_seconds=30):
    """Return the newest fresh, verified Angel One tick for an exact instrument."""
    matches = []
    for tick in ticks or []:
        try:
            matches_exchange = int(tick.get("exchange_type", 0)) == int(exchange_type)
        except (TypeError, ValueError, OverflowError):
            continue
        if (
            matches_exchange
            and str(tick.get("instrument_token", "")) == str(token)
            and tick.get("exchange_time_verified") is True
        ):
            matches.append(tick)
    if not matches:
        return None
    tick = max(matches, key=lambda item: str(item.get("exchange_timestamp", "")))
    freshness, _ = classify_tick_freshness(
        tick, now=now, max_age_seconds=max_age_seconds
    )
    if freshness != "FRESH":
        return None
    try:
        price = float(tick["ltp"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return dict(tick)


def ticks_to_minute_bars(ticks, exchange_type, token, *, limit=500):
    """Build session-only one-minute OHLC bars from verified exchange-time ticks."""
    rows = []
    for tick in ticks or []:
        try:
            if (
                int(tick.get("exchange_type", 0)) != int(exchange_type)
                or str(tick.get("instrument_token", "")) != str(token)
                or tick.get("exchange_time_verified") is not True
            ):
                continue
            stamp = pd.Timestamp(tick["exchange_timestamp"])
            price = float(tick["ltp"])
            if stamp.tzinfo is None or not math.isfinite(price) or price <= 0:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        rows.append((stamp, price))
    if not rows:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close"])
    frame = pd.DataFrame(rows, columns=["Datetime", "Price"])
    frame = frame.drop_duplicates(subset=["Datetime"]).sort_values("Datetime")
    bars = frame.set_index("Datetime")["Price"].resample("1min").ohlc().dropna()
    bars.columns = ["Open", "High", "Low", "Close"]
    return bars.tail(max(1, int(limit)))
