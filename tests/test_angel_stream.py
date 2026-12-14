from datetime import datetime
from zoneinfo import ZoneInfo

from backend.angel_stream import classify_tick_freshness

IST = ZoneInfo("Asia/Kolkata")


def test_fresh_exchange_tick_is_accepted():
    now = datetime(2026, 12, 14, 10, 0, 10, tzinfo=IST)
    tick = {"exchange_timestamp": "2026-12-14T10:00:00+05:30"}
    assert classify_tick_freshness(tick, now=now) == ("FRESH", 10.0)


def test_old_exchange_tick_is_rejected():
    now = datetime(2026, 12, 14, 10, 1, 0, tzinfo=IST)
    tick = {"exchange_timestamp": "2026-12-14T10:00:00+05:30"}
    label, age = classify_tick_freshness(tick, now=now)
    assert label == "STALE"
    assert age == 60.0


def test_future_exchange_tick_is_rejected():
    now = datetime(2026, 12, 14, 10, 0, 0, tzinfo=IST)
    tick = {"exchange_timestamp": "2026-12-14T10:00:03+05:30"}
    label, age = classify_tick_freshness(tick, now=now)
    assert label == "FUTURE"
    assert age == -3.0


def test_naive_or_missing_timestamp_is_invalid():
    now = datetime(2026, 12, 14, 10, 0, 0, tzinfo=IST)
    assert classify_tick_freshness({"exchange_timestamp": "2026-12-14T10:00:00"}, now=now) == ("INVALID", None)
    assert classify_tick_freshness({}, now=now) == ("INVALID", None)


def test_tick_at_freshness_boundary_is_accepted():
    now = datetime(2026, 12, 14, 10, 0, 30, tzinfo=IST)
    tick = {"exchange_timestamp": "2026-12-14T10:00:00+05:30"}
    assert classify_tick_freshness(tick, now=now) == ("FRESH", 30.0)
