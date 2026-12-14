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

def test_manager_adds_validated_nfo_subscription():
    from backend.angel_stream import AngelOneStreamManager

    class FakeThread:
        def is_alive(self):
            return True

    class FakeClient:
        def subscribe(self, token_groups, mode=2):
            return token_groups == [{"exchangeType": 2, "tokens": ["123456"]}] and mode == 2

    manager = AngelOneStreamManager()
    manager._client = FakeClient()
    manager._thread = FakeThread()
    assert manager.subscribe([{"exchangeType": 2, "tokens": ["123456"]}]) is True
    assert (2, "123456") in manager._subscriptions


def test_manager_rejects_invalid_nfo_subscription_before_send():
    from backend.angel_stream import AngelOneStreamManager

    manager = AngelOneStreamManager()
    try:
        manager.subscribe([{"exchangeType": 2, "tokens": ["ABC"]}])
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid NFO token must be rejected.")


def test_manager_rejects_subscription_when_socket_thread_not_alive():
    from backend.angel_stream import AngelOneStreamManager

    manager = AngelOneStreamManager()
    assert manager.subscribe([{"exchangeType": 2, "tokens": ["123456"]}]) is False

def test_manager_does_not_resend_duplicate_subscriptions():
    from backend.angel_stream import AngelOneStreamManager

    class FakeThread:
        def is_alive(self):
            return True

    class FakeClient:
        def __init__(self):
            self.calls = 0
        def subscribe(self, token_groups, mode=2):
            self.calls += 1
            return True

    manager = AngelOneStreamManager()
    client = FakeClient()
    manager._client = client
    manager._thread = FakeThread()
    group = [{"exchangeType": 2, "tokens": ["123456"]}]
    assert manager.subscribe(group) is True
    assert manager.subscribe(group) is True
    assert client.calls == 1
