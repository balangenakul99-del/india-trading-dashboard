"""UI-independent MegaBull read-only market-data adapter.

No Streamlit imports, secrets access, logging of credentials, or order methods.
The API currently returns no exchange timestamp for LTP; the adapter therefore
marks exchange_time_verified=False and never upgrades local fetch time to it.
"""
from __future__ import annotations

import io
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pandas as pd
import requests

BASE_URL = "https://api.megabull.in"
INSTRUMENTS_HOST = "megabull-open.s3.us-east-1.amazonaws.com"
IST = ZoneInfo("Asia/Kolkata")
DEFAULT_TIMEOUT = (5, 15)


class MarketDataError(RuntimeError):
    """Raised when market data is unavailable or fails validation."""


def _headers(api_key: str) -> dict:
    key = str(api_key or "").strip()
    if not key:
        raise MarketDataError("MegaBull API key is not configured.")
    return {"api-key": key, "accept": "application/json"}


def _get_json(path: str, api_key: str, session=requests) -> dict:
    try:
        response = session.get(
            BASE_URL + path, headers=_headers(api_key),
            timeout=DEFAULT_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise MarketDataError("MegaBull market-data request failed.") from exc
    if response.status_code != 200:
        raise MarketDataError(f"MegaBull returned HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise MarketDataError("MegaBull returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise MarketDataError("MegaBull returned an unexpected response shape.")
    return payload


def fetch_instrument_master(api_key: str, session=requests) -> pd.DataFrame:
    """Download and validate the instrument master from the documented endpoint."""
    payload = _get_json("/api/marketwatch/instruments", api_key, session=session)
    url = str(payload.get("downloadUrl") or "")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != INSTRUMENTS_HOST:
        raise MarketDataError("Instrument master download host failed validation.")
    try:
        response = session.get(url, timeout=(5, 25))
        response.raise_for_status()
        frame = pd.read_csv(io.BytesIO(response.content), dtype=str)
    except Exception as exc:
        raise MarketDataError("Instrument master could not be downloaded or parsed.") from exc
    frame.columns = [str(c).strip() for c in frame.columns]
    required = {"tradingSymbol", "instrumentName", "instrumentToken"}
    if frame.empty or not required.issubset(frame.columns):
        raise MarketDataError("Instrument master is empty or missing required columns.")
    frame["instrumentToken"] = frame["instrumentToken"].fillna("").astype(str).str.strip()
    return frame


def fetch_ltp(api_key: str, instrument_token: str, session=requests) -> dict:
    """Fetch LTP; exchange timestamp deliberately remains unverified."""
    token = str(instrument_token or "").strip()
    if not token.isdigit():
        raise ValueError("Instrument token must contain digits only.")
    payload = _get_json(f"/api/marketwatch/ltp/{token}", api_key, session=session)
    returned_token = str(payload.get("instrumentToken") or "").strip()
    if not returned_token:
        raise MarketDataError("MegaBull quote omitted its instrument token.")
    if returned_token != token:
        raise MarketDataError("MegaBull returned a quote for a different token.")
    exchange = str(payload.get("exchange") or "").strip().upper()
    if not exchange:
        raise MarketDataError("MegaBull quote omitted its exchange identifier.")
    try:
        ltp = float(payload.get("ltp"))
    except (TypeError, ValueError) as exc:
        raise MarketDataError("MegaBull returned an invalid LTP.") from exc
    if not pd.notna(ltp) or ltp <= 0:
        raise MarketDataError("MegaBull returned a non-positive LTP.")
    return {
        "instrument_token": token,
        "symbol": str(payload.get("displayName") or ""),
        "exchange": exchange,
        "ltp": ltp,
        "fetched_at": datetime.now(IST).isoformat(),
        "exchange_timestamp": None,
        "exchange_time_verified": False,
        "source": "MegaBull REST LTP",
    }


def fetch_quotes(api_key: str, instrument_tokens, session=requests) -> dict:
    """Fetch tokens independently and preserve per-token errors."""
    result = {"quotes": {}, "errors": {}}
    for token in dict.fromkeys(str(t).strip() for t in instrument_tokens):
        try:
            result["quotes"][token] = fetch_ltp(api_key, token, session=session)
        except Exception as exc:
            result["errors"][token] = str(exc)
    return result
