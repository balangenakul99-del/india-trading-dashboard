"""Conservative F&O decision gate. This module never submits orders."""
from math import isfinite


def _finite(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def assess_option_candidate(*, technical, option_type, expected_return,
                            profitable_probability, premium, lot_size,
                            capital=1500.0, deployment_fraction=0.90,
                            open_positions=None, quote_validation=None):
    """Return BUY_CE, BUY_PE or NO_TRADE with explicit reasons.

    Scenario probabilities are supporting evidence, never certainty. This is
    a decision assessment only; a separate risk gate and paper adapter are
    required before any virtual order can be considered.
    """
    reasons = []
    if not isinstance(technical, dict) or not technical.get("available"):
        return {"decision": "NO_TRADE", "reasons": ["Technical analysis is unavailable."]}
    bias = str(technical.get("bias", ""))
    expected = _finite(expected_return)
    probability = _finite(profitable_probability)
    premium_value = _finite(premium)
    units = _finite(lot_size)
    cap = _finite(capital)
    deploy = _finite(deployment_fraction)
    if option_type not in ("CE", "PE"):
        reasons.append("Unknown option type.")
    else:
        required_bias = "CE bias" if option_type == "CE" else "PE bias"
        if bias != required_bias:
            reasons.append(f"Technical gate requires {required_bias}; received {bias or 'no bias'}.")
    if expected is None or expected <= 0:
        reasons.append("Simulated expected return is not positive or is unavailable.")
    if probability is None or probability < 0.55 or probability > 1:
        reasons.append("Simulated profitable-close probability is below 55% or invalid.")
    if premium_value is None or premium_value <= 0:
        reasons.append("Option premium is invalid.")
    if units is None or units <= 0 or not units.is_integer():
        reasons.append("Verified whole-number contract lot size is required.")
    if cap is None or cap <= 0 or cap > 1500 or deploy is None or not 0 < deploy <= 0.90:
        reasons.append("Simulation budget or deployment fraction violates the configured cap.")
    elif premium_value is not None and units is not None and premium_value * units > cap * deploy:
        reasons.append("One lot exceeds the permitted premium deployment.")
    try:
        position_value = _finite(open_positions)
        if position_value is None or not position_value.is_integer():
            raise ValueError
        positions = int(position_value)
        if positions < 0:
            raise ValueError
        if positions > 0:
            reasons.append("An open position already exists.")
    except (TypeError, ValueError, OverflowError):
        reasons.append("Open-position count is invalid.")
    if quote_validation is not None and not quote_validation.get("allowed", False):
        reasons.extend(quote_validation.get("reasons", ["Quote/risk validation failed."]))
    if reasons:
        return {"decision": "NO_TRADE", "reasons": list(dict.fromkeys(reasons))}
    return {
        "decision": "BUY_CE" if option_type == "CE" else "BUY_PE",
        "reasons": [
            f"Technical bias agrees with {option_type}.",
            "Scenario expected return is positive and simulated profitable-close probability meets the research threshold.",
            "One-lot premium fits the configured paper budget.",
        ],
    }
