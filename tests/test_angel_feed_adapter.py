import pandas as pd
import pytest

from backend.angel_feed_adapter import fresh_index_tick, fresh_option_rows, verified_contract_from_master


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



def test_verified_contract_from_master_converts_tick_size_to_rupees():
    contract = verified_contract_from_master(
        _master(), "NIFTY26DEC25000CE", now=NOW, master_loaded_at=NOW
    )
    assert contract["token"] == "123456"
    assert contract["lot_size"] == 65
    assert contract["tick_size"] == pytest.approx(0.05)
    assert contract["source"] == "ANGEL_ONE_MASTER"


def test_verified_contract_requires_exact_unique_unexpired_master_row():
    duplicate = pd.concat([_master(), _master()], ignore_index=True)
    with pytest.raises(ValueError, match="exactly one"):
        verified_contract_from_master(duplicate, "NIFTY26DEC25000CE", now=NOW, master_loaded_at=NOW)
    expired = _master().assign(expiry="01DEC2026")
    with pytest.raises(ValueError, match="expiry"):
        verified_contract_from_master(expired, "NIFTY26DEC25000CE", now=NOW, master_loaded_at=NOW)



def test_verified_contract_uses_ist_date_for_utc_timestamp():
    # 20:00 UTC on 31 Dec is already 01:30 IST on 1 Jan.
    utc_now = pd.Timestamp("2026-12-31T20:00:00Z")
    expired = _master().assign(expiry="31DEC2026")
    with pytest.raises(ValueError, match="expiry"):
        verified_contract_from_master(
            expired, "NIFTY26DEC25000CE",
            now=utc_now, master_loaded_at=utc_now,
        )


def test_verified_contract_rejects_stale_master_timestamp():
    stale_master_time = NOW - pd.Timedelta(hours=25)
    with pytest.raises(ValueError, match="master is stale"):
        verified_contract_from_master(
            _master(), "NIFTY26DEC25000CE",
            now=NOW, master_loaded_at=stale_master_time,
        )
