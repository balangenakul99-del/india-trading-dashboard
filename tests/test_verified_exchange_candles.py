from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from backend.auto_fno import _verified_exchange_candles

IST = ZoneInfo("Asia/Kolkata")


def candle_frame(start, count=35):
    index = pd.date_range(start=start, periods=count, freq="5min")
    return pd.DataFrame(
        {"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.5, "Volume": 10},
        index=index,
    )


def test_accepts_fresh_contiguous_completed_exchange_candles():
    now = datetime(2026, 12, 21, 12, 0, 10, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 5, tzinfo=IST))
    assert _verified_exchange_candles(frame, now=now)


def test_rejects_gap_in_exchange_candle_history():
    now = datetime(2026, 12, 21, 12, 0, 10, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 5, tzinfo=IST))
    shifted = list(frame.index)
    for i in range(20, len(shifted)):
        shifted[i] = shifted[i] + timedelta(minutes=5)
    frame.index = pd.DatetimeIndex(shifted)
    now = datetime(2026, 12, 21, 12, 5, 10, tzinfo=IST)
    assert not _verified_exchange_candles(frame, now=now)


def test_rejects_stale_completed_candles():
    now = datetime(2026, 12, 21, 13, 0, 0, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 5, tzinfo=IST))
    assert not _verified_exchange_candles(frame, now=now)


def test_rejects_naive_exchange_candle_index():
    now = datetime(2026, 12, 21, 12, 0, 10, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 5))
    assert not _verified_exchange_candles(frame, now=now)


def test_rejects_insufficient_exchange_candles():
    now = datetime(2026, 12, 21, 12, 0, 10, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 5, tzinfo=IST), count=34)
    assert not _verified_exchange_candles(frame, now=now)



def test_rejects_malformed_ohlc_relationships():
    now = datetime(2026, 12, 21, 12, 0, 10, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 5, tzinfo=IST))
    frame.iloc[-1, frame.columns.get_loc("High")] = 99.5
    assert not _verified_exchange_candles(frame, now=now)


def test_rejects_unaligned_five_minute_bar_timestamps():
    now = datetime(2026, 12, 21, 12, 1, 10, tzinfo=IST)
    frame = candle_frame(datetime(2026, 12, 21, 9, 6, tzinfo=IST))
    assert not _verified_exchange_candles(frame, now=now)
