import numpy as np
import pandas as pd
import pytest

from backend.option_selection import (
    black_scholes_greeks, black_scholes_price, implied_volatility, rank_option_candidates,
)


def _now():
    return pd.Timestamp("2026-12-14T11:00:00+05:30").to_pydatetime()


def _paths(horizon=5):
    rng = np.random.default_rng(42)
    steps = rng.normal(0.0001, 0.001, (300, horizon))
    return 25000 * np.exp(np.column_stack([np.zeros(300), np.cumsum(steps, axis=1)]))


def _rows():
    return pd.DataFrame([{
        "symbol": "NIFTY26DEC25000CE", "token": "123456",
        "strike_num": 25000, "lot_size": 10, "expiry": "31DEC2026",
        "ltp": 100.0, "quote_time": _now().isoformat(), "tick_size": 5.0,
    }])


def test_black_scholes_and_implied_volatility_round_trip():
    price = float(black_scholes_price(np.array([25000.0]), 25000, 0.05, 0.20, "CE")[0])
    iv = implied_volatility(price, 25000, 25000, 0.05, "CE")
    assert iv == pytest.approx(0.20, rel=1e-4)


def test_black_scholes_greeks_are_consistent_for_calls_and_puts():
    call = black_scholes_greeks(25000, 25000, 0.05, 0.20, "CE")
    put = black_scholes_greeks(25000, 25000, 0.05, 0.20, "PE")

    assert call["Theoretical premium"] == pytest.approx(
        black_scholes_price(np.array([25000.0]), 25000, 0.05, 0.20, "CE")[0]
    )
    assert call["Delta"] == pytest.approx(0.538, abs=0.002)
    assert put["Delta"] == pytest.approx(call["Delta"] - 1.0)
    assert call["Gamma"] > 0
    assert call["Vega per 1 IV point"] > 0
    assert call["Theta/day"] < 0
    assert put["Theta/day"] < 0


def test_black_scholes_greeks_reject_invalid_inputs():
    assert black_scholes_greeks(0, 25000, 0.05, 0.20, "CE") is None
    assert black_scholes_greeks(25000, 25000, 0.05, 0.20, "OTHER") is None

def test_implied_volatility_rejects_unrepresentable_market_premium():
    # A call premium cannot exceed the underlying spot in the Black-Scholes model.
    assert implied_volatility(26000, 25000, 25000, 0.05, "CE") is None


def test_candidate_ranking_requires_verified_contract_specs_and_budget():
    ranked, selected = rank_option_candidates(
        _paths(), 25000, _rows(), 5, budget=1500, deploy_pct=90, now=_now()
    )
    assert len(ranked) == 1
    assert ranked.iloc[0]["Lot size"] == 10
    assert ranked.iloc[0]["Exchange timestamp"] is None
    assert bool(ranked.iloc[0]["Exchange timestamp verified"]) is False
    assert ranked.iloc[0]["Capital required"] == 1000
    assert selected is None or selected["Option"] == "NIFTY26DEC25000CE"


def test_candidate_rejects_missing_lot_size_instead_of_guessing():
    rows = _rows()
    rows.loc[0, "lot_size"] = np.nan
    with pytest.raises(ValueError, match="no fallback"):
        rank_option_candidates(_paths(), 25000, rows, 5, now=_now())


def test_candidate_enforces_1500_cap_and_90_percent_deployment():
    with pytest.raises(ValueError, match="Budget"):
        rank_option_candidates(_paths(), 25000, _rows(), 5, budget=1501, now=_now())
    with pytest.raises(ValueError, match="Budget"):
        rank_option_candidates(_paths(), 25000, _rows(), 5, deploy_pct=100, now=_now())


def test_candidate_rejects_stale_local_quote_fetch_time():
    rows = _rows()
    rows.loc[0, "quote_time"] = "2026-12-14T10:58:00+05:30"
    with pytest.raises(ValueError, match="No option passed"):
        rank_option_candidates(_paths(), 25000, rows, 5, now=_now())



def test_candidate_preserves_verified_exchange_timestamp_metadata():
    rows = _rows()
    rows["exchange_timestamp"] = "2026-12-14T10:59:55+05:30"
    rows["exchange_timestamp_verified"] = True
    ranked, _ = rank_option_candidates(
        _paths(), 25000, rows, 5, budget=1500, deploy_pct=90, now=_now()
    )
    assert ranked.iloc[0]["Exchange timestamp"] == "2026-12-14T10:59:55+05:30"
    assert bool(ranked.iloc[0]["Exchange timestamp verified"]) is True
