import numpy as np
import pandas as pd

from backend.scenario_engine import generate_paths, indicator_projected_path, research_bias


def history(n=120):
    idx = pd.date_range("2026-12-01 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    close = 25000 * np.exp(np.cumsum(np.random.default_rng(7).normal(0.0001, 0.0008, n)))
    return pd.DataFrame({"Close": close}, index=idx)


def test_scenario_paths_are_reproducible_and_positive():
    frame = history()
    a, meta_a = generate_paths(frame, scenario_count=1000, horizon_bars=12, seed=9)
    b, meta_b = generate_paths(frame, scenario_count=1000, horizon_bars=12, seed=9)
    assert a.shape == (1000, 13)
    assert np.isfinite(a).all()
    assert (a > 0).all()
    assert np.array_equal(a, b)
    assert meta_a["sample_count"] == meta_b["sample_count"]


def test_scenario_rejects_unbounded_dimensions():
    frame = history()
    for kwargs in ({"scenario_count": 10001}, {"horizon_bars": 79}):
        try:
            generate_paths(frame, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("Oversized scenario requests must be rejected")


def test_scenario_rejects_insufficient_history():
    try:
        generate_paths(history(20))
    except ValueError as exc:
        assert "40" in str(exc)
    else:
        raise AssertionError("Insufficient history must fail")


def test_indicator_projection_is_anchored_and_finite():
    projection, meta = indicator_projected_path(
        25000,
        {"available": True, "atr": 20, "trend5": "Bullish",
         "trend15": "Bullish", "trend60": "Bullish",
         "macd_hist": 2, "rsi": 58, "vwap": 24990},
        0.2, 12,
    )
    assert len(projection) == 13
    assert projection[0] == 25000
    assert np.isfinite(projection).all()
    assert meta["label"] == "Bullish tilt"


def test_research_bias_is_bounded():
    score, evidence = research_bias(
        nifty={"Trend": "Intraday uptrend", "Momentum": "improving"},
        bank={"Session change %": 1.2},
        read={"breadth_pct": 90},
    )
    assert -0.35 <= score <= 0.35
    assert evidence
