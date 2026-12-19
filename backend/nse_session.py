"""Conservative NSE F&O regular-session verifier.

The embedded 2026 holiday set is sourced from NSE F&O Circular NSE/FAOP/71777
dated 12 December 2025. Unknown calendar years and special sessions fail closed.
"""
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SUPPORTED_YEAR = 2026
FNO_HOLIDAYS = frozenset(date.fromisoformat(value) for value in (
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28",
    "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
    "2026-11-10", "2026-11-24", "2026-12-25",
))


def is_verified_fno_session(value):
    """True only for supported-year weekdays inside regular F&O market hours."""
    if not isinstance(value, datetime) or value.tzinfo is None:
        return False
    local = value.astimezone(IST)
    if local.year != SUPPORTED_YEAR:
        return False
    if local.weekday() >= 5 or local.date() in FNO_HOLIDAYS:
        return False
    return time(9, 15) <= local.time().replace(tzinfo=None) <= time(15, 30)



def is_verified_fno_entry_window(value):
    """True only during the regular session and before the 15:15 IST entry cutoff."""
    if not is_verified_fno_session(value):
        return False
    local = value.astimezone(IST)
    return local.time().replace(tzinfo=None) < time(15, 15)
