import numpy as np
import pandas as pd

from backend.fno_engine import evaluate_fno_setup


def candles(n=120):
    idx = pd.date_range("2026-12-01 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    close = 25000 + np.arange(n, dtype=float) * 2
    return pd.DataFrame({
        "Open": close - 1, "High": close + 3, "Low": close - 3,
        "Close": close, "Volume": np.full(n, 1000),
    }, index=idx)


def test_orchestrator_fails_closed_without_exchange_timestamp():
    frame = candles()
    result = evaluate_fno_setup(
        candles_5m=frame, candles_15m=frame, candles_60m=frame,
        option_candidate={
            "option_type": "CE", "premium": 10, "lot_size": 65,
            "expected_return": 0.10, "profitable_probability": 0.70,
            "lots": 1,
        },
        quote_fetched_at="2026-12-14T11:00:00+05:30",
        exchange_timestamp_verified=False,
        scenario_count=100, horizon_bars=4, seed=1,
        now=pd.Timestamp("2026-12-14T11:00:00+05:30").to_pydatetime(),
    )
    assert result["decision"] == "NO_TRADE"
    assert result["research_only"] is True
    assert result["order_submitted"] is False
    assert any("Exchange timestamp" in reason for reason in result["reasons"])


def test_orchestrator_no_trade_on_missing_candidate():
    frame = candles()
    result = evaluate_fno_setup(
        candles_5m=frame, candles_15m=frame, candles_60m=frame,
        option_candidate=None, scenario_count=100, horizon_bars=4,
    )
    assert result["decision"] == "NO_TRADE"
    assert result["order_submitted"] is not True



def test_selected_option_requires_its_own_fresh_verified_exchange_tick():
    from backend.fno_engine import _verified_fresh_option_tick

    now = pd.Timestamp("2026-12-14T11:00:10+05:30").to_pydatetime()
    fresh = {
        "exchange_timestamp": "2026-12-14T11:00:00+05:30",
        "exchange_timestamp_verified": True,
    }
    assert _verified_fresh_option_tick(fresh, now=now) is True

    stale = dict(fresh, exchange_timestamp="2026-12-14T10:59:39+05:30")
    assert _verified_fresh_option_tick(stale, now=now) is False

    future = dict(fresh, exchange_timestamp="2026-12-14T11:00:13+05:30")
    assert _verified_fresh_option_tick(future, now=now) is False

    unverified = dict(fresh, exchange_timestamp_verified=False)
    assert _verified_fresh_option_tick(unverified, now=now) is False

    naive = dict(fresh, exchange_timestamp="2026-12-14T11:00:00")
    assert _verified_fresh_option_tick(naive, now=now) is False
