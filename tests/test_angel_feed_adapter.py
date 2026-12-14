import pandas as pd
import pytest

from backend.angel_feed_adapter import fresh_index_tick, fresh_option_rows


NOW = pd.Timestamp("2026-12-14T11:00:10+05:30").to_pydatetime()


def _tick(exchange, token, stamp="2026-12-14T11:00:00+05:30"):
    return {
        "exchange_type": exchange,
        "instrument_token": token,
        "ltp": 100.0,
        "exchange_timestamp": stamp,
        "received_at": "2026-12-14T11:00:10+05:30",
        "exchange_time_verified": True,
    }


def _master():
    return pd.DataFrame([{
        "name": "NIFTY", "instrumenttype": "OPTIDX", "exch_seg": "NFO",
        "symbol": "NIFTY26DEC25000CE", "token": "123456",
        "expiry": "31DEC2026", "strike": "2500000",
        "lotsize": "65", "tick_size": "5",
    }])


def test_fresh_index_tick_is_selected():
    tick = _tick(1, "99926000")
    assert fresh_index_tick([tick], "NIFTY", now=NOW)["ltp"] == 100.0


def test_stale_index_tick_is_rejected():
    tick = _tick(1, "99926000", "2026-12-14T10:59:00+05:30")
    with pytest.raises(ValueError, match="STALE"):
        fresh_index_tick([tick], "NIFTY", now=NOW)


def test_fresh_option_tick_maps_to_contract_with_exchange_timestamp():
    rows, rejected = fresh_option_rows(
        _master(), [_tick(2, "123456")], "NIFTY", "2026-12-31", now=NOW
    )
    assert not rejected
    assert rows.iloc[0]["lot_size"] == 65
    assert bool(rows.iloc[0]["exchange_timestamp_verified"]) is True
    assert rows.iloc[0]["exchange_timestamp"] == "2026-12-14T11:00:00+05:30"


def test_stale_option_tick_is_not_used():
    with pytest.raises(ValueError, match="No fresh verified"):
        fresh_option_rows(
            _master(), [_tick(2, "123456", "2026-12-14T10:59:00+05:30")],
            "NIFTY", "2026-12-31", now=NOW
        )


def test_missing_contract_spec_is_rejected():
    master = _master().drop(columns=["lotsize"])
    with pytest.raises(ValueError, match="incomplete"):
        fresh_option_rows(master, [_tick(2, "123456")], "NIFTY", "2026-12-31", now=NOW)


def test_unverified_option_tick_is_rejected():
    tick = _tick(2, "123456")
    tick["exchange_time_verified"] = False
    with pytest.raises(ValueError, match="No fresh verified"):
        fresh_option_rows(_master(), [tick], "NIFTY", "2026-12-31", now=NOW)



def test_unverified_index_tick_is_rejected():
    tick = _tick(1, "99926000")
    tick["exchange_time_verified"] = False
    with pytest.raises(ValueError, match="fresh exchange time"):
        fresh_index_tick([tick], "NIFTY", now=NOW)
