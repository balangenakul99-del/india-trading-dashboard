from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend.account_snapshot import summarize_account_snapshot

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=IST)


def snapshot(**overrides):
    result = {
        "captured_at": NOW.isoformat(),
        "orders": [],
        "positions": [],
        "rms": {"availablecash": "1500"},
    }
    result.update(overrides)
    return result


def test_summarizes_fresh_account_with_no_nfo_exposure():
    result = summarize_account_snapshot(snapshot(), now=NOW)
    assert result["age_seconds"] == 0
    assert result["open_positions"] == []
    assert result["pending_orders"] == []
    assert result["available_cash"] == 1500


def test_detects_open_nfo_position_and_pending_order():
    result = summarize_account_snapshot(
        snapshot(
            positions=[{"exchange": "NFO", "tradingsymbol": "NIFTYCE", "netqty": "65"}],
            orders=[{"exchange": "NFO", "orderid": "1", "orderstatus": "open"}],
        ),
        now=NOW,
    )
    assert len(result["open_positions"]) == 1
    assert len(result["pending_orders"]) == 1


def test_ignores_terminal_and_non_nfo_orders():
    result = summarize_account_snapshot(
        snapshot(orders=[
            {"exchange": "NFO", "orderstatus": "complete"},
            {"exchange": "NSE", "orderstatus": "open"},
        ]),
        now=NOW,
    )
    assert result["pending_orders"] == []


def test_rejects_stale_or_naive_snapshot_timestamp():
    stale = snapshot(captured_at=(NOW - timedelta(seconds=31)).isoformat())
    with pytest.raises(ValueError, match="stale"):
        summarize_account_snapshot(stale, now=NOW)
    naive = snapshot(captured_at="2026-12-21T10:00:00")
    with pytest.raises(ValueError, match="timezone-aware"):
        summarize_account_snapshot(naive, now=NOW)


def test_rejects_invalid_position_or_cash_values():
    with pytest.raises(ValueError, match="position quantity"):
        summarize_account_snapshot(
            snapshot(positions=[{"exchange": "NFO", "netqty": "bad"}]), now=NOW
        )
    with pytest.raises(ValueError, match="available cash"):
        summarize_account_snapshot(snapshot(rms={"availablecash": "bad"}), now=NOW)
