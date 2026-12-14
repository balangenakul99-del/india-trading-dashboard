import numpy as np
import pandas as pd

from backend.technical_analysis import analyze_market, prepare_candles


def candles(n=100, trend=1.0):
    index = pd.date_range("2026-12-01 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    close = 25000 + np.arange(n) * trend
    return pd.DataFrame({
        "Open": close - 1,
        "High": close + 3,
        "Low": close - 3,
        "Close": close,
        "Volume": np.full(n, 1000),
    }, index=index)


def test_analysis_requires_sufficient_valid_5m_data():
    result = analyze_market(candles(20), candles(50), candles(50))
    assert result["available"] is False


def test_analysis_returns_consistent_metrics_and_frames():
    frame = candles()
    result = analyze_market(frame, frame, frame)
    assert result["available"] is True
    assert result["trend5"] == "Bullish"
    assert result["trend15"] == "Bullish"
    assert result["trend60"] == "Bullish"
    assert result["atr"] > 0
    assert result["support"] <= result["resistance"]
    assert len(result["frame5"]) == len(frame)


def test_prepare_candles_drops_invalid_ohlc_rows():
    frame = candles()
    frame.loc[frame.index[-1], "Close"] = np.nan
    prepared = prepare_candles(frame)
    assert prepared["Close"].notna().all()
    assert len(prepared) == len(frame) - 1
