"""Official NSE index-option contract specifications (market lot and tick size)."""
from __future__ import annotations

import io
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests

NSE_LOT_SIZE_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
NSE_CONTRACT_INFO_URL = "https://www.nseindia.com/products-services/equity-derivatives-contract-information"
IST = ZoneInfo("Asia/Kolkata")
INDEX_OPTION_TICK_SIZE_PAISE = 5.0


class ContractSpecError(RuntimeError):
    """Raised when official exchange contract specifications are unavailable."""


def fetch_nse_lot_sizes(session=requests) -> pd.DataFrame:
    """Fetch NSE's public permitted-market-lot CSV; never substitute hardcoded lots."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
        "Referer": NSE_CONTRACT_INFO_URL,
    }
    try:
        response = session.get(NSE_LOT_SIZE_URL, headers=headers, timeout=(6, 20))
        response.raise_for_status()
        frame = pd.read_csv(io.BytesIO(response.content), dtype=str)
    except Exception as exc:
        raise ContractSpecError("NSE permitted-lot-size file could not be fetched or parsed. No guessed lot size will be used.") from exc
    frame.columns = [str(column).strip().upper() for column in frame.columns]
    if not {"UNDERLYING", "SYMBOL"}.issubset(frame.columns) or frame.empty:
        raise ContractSpecError("NSE lot-size file has an unexpected schema.")
    frame["SYMBOL"] = frame["SYMBOL"].fillna("").astype(str).str.strip().str.upper()
    return frame


def lookup_index_option_spec(lot_frame: pd.DataFrame, underlying: str, expiry) -> dict:
    """Resolve the permitted lot for an index-option expiry month from NSE's CSV."""
    symbols = {"NIFTY": "NIFTY", "BANKNIFTY": "BANKNIFTY"}
    key = str(underlying or "").strip().upper()
    if key not in symbols:
        raise ContractSpecError(f"Unsupported index-option underlying: {underlying!r}.")
    if isinstance(expiry, datetime):
        expiry_date = expiry.date()
    elif isinstance(expiry, date):
        expiry_date = expiry
    else:
        parsed = pd.to_datetime(expiry, errors="coerce")
        if pd.isna(parsed):
            parsed = pd.to_datetime(expiry, format="%d%b%Y", errors="coerce")
        if pd.isna(parsed):
            raise ContractSpecError("Option expiry is invalid.")
        expiry_date = parsed.date()
    month_column = expiry_date.strftime("%b-%y").upper()
    if lot_frame is None or lot_frame.empty or month_column not in lot_frame.columns:
        raise ContractSpecError(f"NSE lot-size file does not contain expiry month {month_column}.")
    rows = lot_frame[lot_frame["SYMBOL"].astype(str).str.strip().str.upper() == symbols[key]]
    if len(rows) != 1:
        raise ContractSpecError(f"NSE lot-size file does not contain exactly one {symbols[key]} row.")
    raw = rows.iloc[0][month_column]
    lot = pd.to_numeric(pd.Series([raw]), errors="coerce").iloc[0]
    if not pd.notna(lot) or float(lot) <= 0 or not float(lot).is_integer():
        raise ContractSpecError(f"NSE has no valid permitted lot size for {symbols[key]} expiry {month_column}.")
    return {
        "underlying": key,
        "expiry_month": month_column,
        "lot_size": int(lot),
        "tick_size_paise": INDEX_OPTION_TICK_SIZE_PAISE,
        "tick_size_rupees": INDEX_OPTION_TICK_SIZE_PAISE / 100.0,
        "lot_size_source": NSE_LOT_SIZE_URL,
        "tick_size_source": "NSE F&O contract specifications",
    }
