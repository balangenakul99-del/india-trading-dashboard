"""Central F&O decision orchestrator; analysis only, never submits orders."""
from __future__ import annotations

from backend.decision import assess_option_candidate
from backend.risk import validate_paper_entry
from backend.scenario_engine import generate_paths
from backend.technical_analysis import analyze_market


def evaluate_fno_setup(*, candles_5m, candles_15m, candles_60m,
                       option_candidate, market=None, nifty=None, bank=None,
                       market_read=None, capital=1500.0,
                       deployment_fraction=0.90, open_positions=0,
                       quote_fetched_at=None,
                       exchange_timestamp_verified=False,
                       scenario_count=1000, horizon_bars=12, seed=20261211,
                       now=None):
    """Return a complete, explainable F&O assessment.

    option_candidate requires: option_type, premium, lot_size, expected_return,
    profitable_probability. This function never places or modifies an order.
    Any missing evidence or failed risk validation yields NO_TRADE.
    """
    technical = analyze_market(candles_5m, candles_15m, candles_60m)
    if not technical.get("available"):
        return {
            "decision": "NO_TRADE",
            "reasons": [technical.get("reason", "Technical analysis unavailable.")],
            "technical": technical,
            "scenario_meta": None,
            "paper_only": True,
            "order_submitted": False,
        }
    if not isinstance(option_candidate, dict):
        return {
            "decision": "NO_TRADE",
            "reasons": ["No option candidate was supplied."],
            "technical": technical,
            "scenario_meta": None,
            "paper_only": True,
            "order_submitted": False,
        }
    try:
        paths, scenario_meta = generate_paths(
            candles_5m, market=market, nifty=nifty, bank=bank,
            read=market_read, scenario_count=scenario_count,
            horizon_bars=horizon_bars, seed=seed,
        )
    except (ValueError, TypeError, ArithmeticError) as exc:
        return {
            "decision": "NO_TRADE",
            "reasons": [f"Scenario engine unavailable: {exc}"],
            "technical": technical,
            "scenario_meta": None,
        }
    del paths  # Simulation metadata is retained; option repricing is performed by the candidate evaluator.
    try:
        premium = option_candidate.get("premium")
        lot_size = option_candidate.get("lot_size")
        risk = validate_paper_entry(
            capital=capital,
            deployment_fraction=deployment_fraction,
            premium=premium,
            lot_size=lot_size,
            lots=option_candidate.get("lots", 1),
            open_positions=open_positions,
            quote_fetched_at=quote_fetched_at,
            exchange_timestamp_verified=exchange_timestamp_verified,
            now=now,
            is_paper=True,
        )
        decision = assess_option_candidate(
            technical=technical,
            option_type=option_candidate.get("option_type"),
            expected_return=option_candidate.get("expected_return"),
            profitable_probability=option_candidate.get("profitable_probability"),
            premium=premium,
            lot_size=lot_size,
            capital=capital,
            deployment_fraction=deployment_fraction,
            open_positions=open_positions,
            quote_validation=risk,
        )
    except Exception as exc:
        return {
            "decision": "NO_TRADE",
            "reasons": [f"Risk/decision validation failed safely: {exc}"],
            "technical": technical,
            "scenario_meta": scenario_meta,
            "paper_only": True,
            "order_submitted": False,
        }
    return {
        "decision": decision["decision"],
        "reasons": decision["reasons"],
        "technical": technical,
        "scenario_meta": scenario_meta,
        "risk": risk,
        "paper_only": True,
        "order_submitted": False,
    }
