from datetime import datetime
from zoneinfo import ZoneInfo

from backend.nse_session import is_verified_fno_session

IST = ZoneInfo("Asia/Kolkata")


def test_regular_2026_fno_session_is_verified():
    assert is_verified_fno_session(datetime(2026, 12, 21, 10, 0, tzinfo=IST))


def test_official_fno_holiday_is_blocked():
    assert not is_verified_fno_session(datetime(2026, 12, 25, 10, 0, tzinfo=IST))


def test_weekend_is_blocked_even_for_muhurat_trading_date():
    assert not is_verified_fno_session(datetime(2026, 11, 8, 10, 0, tzinfo=IST))


def test_unknown_year_fails_closed():
    assert not is_verified_fno_session(datetime(2027, 1, 4, 10, 0, tzinfo=IST))


def test_outside_regular_hours_is_blocked():
    assert not is_verified_fno_session(datetime(2026, 12, 21, 9, 0, tzinfo=IST))


def test_naive_datetime_is_not_verified():
    assert not is_verified_fno_session(datetime(2026, 12, 21, 10, 0))
