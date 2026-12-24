from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.angel_dashboard import (
    latest_fresh_tick,
    resolve_dashboard_instruments,
    ticks_to_minute_bars,
)

IST = ZoneInfo("Asia/Kolkata")


def sample_master():
    return pd.DataFrame([
        {"token": "99926000", "symbol": "Nifty 50", "name": "NIFTY 50",
         "exch_seg": "NSE", "instrumenttype": "AMXIDX"},
        {"token": "99926009", "symbol": "Nifty Bank", "name": "NIFTY BANK",
         "exch_seg": "NSE", "instrumenttype": "AMXIDX"},
        {"token": "99919000", "symbol": "SENSEX", "name": "SENSEX",
         "exch_seg": "BSE", "instrumenttype": "AMXIDX"},
        {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE",
         "exch_seg": "NSE", "instrumenttype": "EQ"},
    ])


def test_resolves_fixed_indexes_sensex_and_exact_nse_equity():
    result = resolve_dashboard_instruments(sample_master(), "reliance")
    assert result["indexes"]["NIFTY 50"] == (1, "99926000")
    assert result["indexes"]["BANK NIFTY"] == (1, "99926009")
    assert result["indexes"]["SENSEX"] == (3, "99919000")
    assert result["equity"] == {
        "symbol": "RELIANCE-EQ", "token": "2885", "exchange_type": 1,
    }


def test_unknown_equity_is_not_guessed():
    result = resolve_dashboard_instruments(sample_master(), "NOTAREALSYMBOL")
    assert result["equity"] is None


def test_ambiguous_equity_is_rejected():
    master = pd.concat([
        sample_master(),
        pd.DataFrame([{
            "token": "2886", "symbol": "RELIANCE-EQ", "name": "RELIANCE",
            "exch_seg": "NSE", "instrumenttype": "EQ",
        }]),
    ], ignore_index=True)
    with pytest.raises(ValueError):
        resolve_dashboard_instruments(master, "RELIANCE")


def test_latest_fresh_tick_requires_exact_verified_exchange_tick():
    now = datetime(2026, 12, 24, 10, 0, 10, tzinfo=IST)
    tick = {
        "exchange_type": 1, "instrument_token": "99926000", "ltp": 25000,
        "exchange_timestamp": "2026-12-24T10:00:05+05:30",
        "exchange_time_verified": True,
    }
    assert latest_fresh_tick([tick], 1, "99926000", now=now) == tick
    assert latest_fresh_tick([tick], 1, "99926009", now=now) is None
    assert latest_fresh_tick([{**tick, "exchange_time_verified": False}], 1,
                              "99926000", now=now) is None


def test_latest_fresh_tick_rejects_stale_and_invalid_price():
    now = datetime(2026, 12, 24, 10, 1, 0, tzinfo=IST)
    tick = {
        "exchange_type": 1, "instrument_token": "99926000", "ltp": 25000,
        "exchange_timestamp": "2026-12-24T10:00:00+05:30",
        "exchange_time_verified": True,
    }
    assert latest_fresh_tick([tick], 1, "99926000", now=now) is None
    fresh = {**tick, "exchange_timestamp": "2026-12-24T10:00:59+05:30",
             "ltp": float("nan")}
    assert latest_fresh_tick([fresh], 1, "99926000", now=now) is None


def test_tick_history_builds_minute_bars_only_for_verified_instrument():
    ticks = [
        {"exchange_type": 1, "instrument_token": "2885", "ltp": 100,
         "exchange_timestamp": "2026-12-24T10:00:01+05:30",
         "exchange_time_verified": True},
        {"exchange_type": 1, "instrument_token": "2885", "ltp": 102,
         "exchange_timestamp": "2026-12-24T10:00:40+05:30",
         "exchange_time_verified": True},
        {"exchange_type": 1, "instrument_token": "2885", "ltp": 101,
         "exchange_timestamp": "2026-12-24T10:01:02+05:30",
         "exchange_time_verified": True},
        {"exchange_type": 1, "instrument_token": "2885", "ltp": 999,
         "exchange_timestamp": "2026-12-24T10:01:03+05:30",
         "exchange_time_verified": False},
        {"exchange_type": 1, "instrument_token": "99926000", "ltp": 50000,
         "exchange_timestamp": "2026-12-24T10:01:04+05:30",
         "exchange_time_verified": True},
    ]
    bars = ticks_to_minute_bars(ticks, 1, "2885")
    assert len(bars) == 2
    assert bars.iloc[0].to_dict() == {
        "Open": 100.0, "High": 102.0, "Low": 100.0, "Close": 102.0,
    }
    assert bars.iloc[1]["Close"] == 101.0
