from datetime import datetime
from zoneinfo import ZoneInfo

from backend.exchange_candles import ExchangeCandleAggregator

IST = ZoneInfo("Asia/Kolkata")


def tick(second, price, sequence, *, volume=1000, token="99926000"):
    stamp = datetime(2026, 12, 15, 10, 0, second, tzinfo=IST)
    return {
        "exchange_type": 1,
        "instrument_token": token,
        "exchange_timestamp": stamp.isoformat(),
        "exchange_timestamp_epoch_ms": int(stamp.timestamp() * 1000),
        "received_at": stamp.isoformat(),
        "sequence_number": sequence,
        "ltp": price,
        "volume_trade_for_day": volume,
        "exchange_time_verified": True,
    }


def test_builds_ohlc_from_exchange_time_ticks_only():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 5, 1, tzinfo=IST)
    baseline = tick(59, 99, 0, volume=970)
    baseline["exchange_timestamp"] = "2026-12-15T09:59:59+05:30"
    baseline["exchange_timestamp_epoch_ms"] = int(
        datetime(2026, 12, 15, 9, 59, 59, tzinfo=IST).timestamp() * 1000
    )
    items = [baseline, tick(1, 100, 1, volume=1000), tick(20, 105, 2, volume=1010),
             tick(50, 98, 3, volume=1025), tick(59, 103, 4, volume=1030)]
    for item in items:
        stamp = datetime.fromisoformat(item["exchange_timestamp"])
        assert agg.add_tick(item, now=stamp.replace(microsecond=0) + __import__("datetime").timedelta(seconds=1))
    bars = agg.completed_bars(1, "99926000", now=now)
    assert len(bars) == 2
    row = bars.iloc[1]
    assert row["Open"] == 100
    assert row["High"] == 105
    assert row["Low"] == 98
    assert row["Close"] == 103
    assert row["Volume"] == 60


def test_partial_current_bar_is_not_returned():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 4, 59, tzinfo=IST)
    item = tick(20, 100, 1)
    assert agg.add_tick(item, now=datetime(2026, 12, 15, 10, 0, 21, tzinfo=IST))
    assert agg.completed_bars(1, "99926000", now=now).empty


def test_duplicate_sequence_timestamp_is_rejected():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 0, 21, tzinfo=IST)
    item = tick(20, 100, 7)
    assert agg.add_tick(item, now=now)
    assert not agg.add_tick(item, now=now)


def test_out_of_order_tick_is_rejected():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 0, 31, tzinfo=IST)
    assert agg.add_tick(tick(30, 101, 2), now=now)
    assert not agg.add_tick(tick(20, 100, 1), now=now)


def test_stale_and_future_ticks_are_rejected():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 1, 0, tzinfo=IST)
    stale = tick(1, 100, 1)
    future = tick(59, 100, 2)
    future["exchange_timestamp"] = "2026-12-15T10:01:03+05:30"
    future["exchange_timestamp_epoch_ms"] = int(
        datetime(2026, 12, 15, 10, 1, 3, tzinfo=IST).timestamp() * 1000
    )
    assert not agg.add_tick(stale, now=now)
    assert not agg.add_tick(future, now=now)


def test_unverified_tick_is_rejected():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 1, 0, tzinfo=IST)
    item = tick(20, 100, 1)
    item["exchange_time_verified"] = False
    assert not agg.add_tick(item, now=now)


def test_token_histories_are_isolated():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 0, 21, tzinfo=IST)
    assert agg.add_tick(tick(20, 100, 1, token="111"), now=now)
    assert not agg.tick_history(1, "222")
    assert agg.tick_history(1, "111")



def test_volume_is_not_attributed_across_missing_candle_intervals():
    agg = ExchangeCandleAggregator()
    first = tick(10, 100, 1, volume=1000)
    later = tick(10, 105, 2, volume=1300)
    later_stamp = datetime(2026, 12, 15, 10, 10, 10, tzinfo=IST)
    later["exchange_timestamp"] = later_stamp.isoformat()
    later["exchange_timestamp_epoch_ms"] = int(later_stamp.timestamp() * 1000)
    assert agg.add_tick(first, now=datetime(2026, 12, 15, 10, 0, 11, tzinfo=IST))
    assert agg.add_tick(later, now=later_stamp.replace(microsecond=0) + __import__("datetime").timedelta(seconds=1))
    bars = agg.completed_bars(1, "99926000", now=datetime(2026, 12, 15, 10, 15, 1, tzinfo=IST))
    assert len(bars) == 2
    assert bars["Volume"].tolist() == [0, 0]



def test_mismatched_exchange_timestamp_fields_are_rejected():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 0, 21, tzinfo=IST)
    item = tick(20, 100, 1)
    item["exchange_timestamp"] = "2026-12-15T10:00:21+05:30"
    assert not agg.add_tick(item, now=now)


def test_negative_sequence_is_rejected():
    agg = ExchangeCandleAggregator()
    now = datetime(2026, 12, 15, 10, 0, 21, tzinfo=IST)
    assert not agg.add_tick(tick(20, 100, -1), now=now)
