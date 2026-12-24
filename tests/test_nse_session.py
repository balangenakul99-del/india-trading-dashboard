from datetime import datetime
from zoneinfo import ZoneInfo

from backend.nse_session import is_verified_fno_entry_window, is_verified_fno_session

IST = ZoneInfo("Asia/Kolkata")


def test_regular_2026_fno_session_is_verified():
    assert is_verified_fno_session(datetime(2026, 12, 21, 10, 0, tzinfo=IST))


def test_official_fno_holiday_is_blocked():
    assert not is_verified_fno_session(datetime(2026, 12, 25, 10, 0, tzinfo=IST))


def test_weekend_and_muhurat_session_are_blocked():
    assert not is_verified_fno_session(datetime(2026, 11, 8, 10, 0, tzinfo=IST))


def test_unknown_year_fails_closed():
    assert not is_verified_fno_session(datetime(2027, 1, 4, 10, 0, tzinfo=IST))


def test_outside_regular_hours_is_blocked():
    assert not is_verified_fno_session(datetime(2026, 12, 21, 9, 0, tzinfo=IST))


def test_naive_datetime_is_not_verified():
    assert not is_verified_fno_session(datetime(2026, 12, 21, 10, 0))



def test_new_entry_window_closes_at_1515_ist():
    assert is_verified_fno_entry_window(datetime(2026, 12, 21, 15, 14, 59, tzinfo=IST))
    assert not is_verified_fno_entry_window(datetime(2026, 12, 21, 15, 15, tzinfo=IST))
    assert not is_verified_fno_entry_window(datetime(2026, 12, 21, 15, 29, tzinfo=IST))



def test_regular_session_is_closed_at_exact_market_close():
    assert not is_verified_fno_session(datetime(2026, 12, 21, 15, 30, tzinfo=IST))
