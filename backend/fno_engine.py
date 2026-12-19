"""Central F&O decision orchestrator; analysis only, never submits orders."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def _verified_fresh_option_tick(candidate, *, now=None, max_age_seconds=30.0,
                                future_tolerance_seconds=2.0):
    """Require an explicitly verified, timezone-aware, fresh exchange tick per option."""
    if not isinstance(candidate, dict) or candidate.get("exchange_timestamp_verified") is not True:
        return False
    raw = candidate.get("exchange_timestamp")
    try:
        stamp = datetime.fromisoformat(str(raw))
        if stamp.tzinfo is None:
            return False
        current = now or datetime.now(IST)
        if current.tzinfo is None:
            return False
        age = (current.astimezone(IST) - stamp.astimezone(IST)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return False
    return -future_tolerance_seconds <= age <= max_age_seconds


from backend.decision import assess_option_candidate
from backend.option_selection import rank_option_candidates
from backend.risk import validate_paper_entry
from backend.scenario_engine import generate_paths
from backend.technical_analysis import analyze_market


def _result(decision, reasons, technical, scenario_meta=None, **extra):
    return {
        "decision": decision,
        "reasons": list(reasons),
        "technical": technical,
        "scenario_meta": scenario_meta,
        "research_only": True,
        "order_submitted": False,
        **extra,
    }


def evaluate_fno_setup(*, candles_5m, candles_15m, candles_60m,
                       option_candidate=None, option_rows=None,
                       market=None, nifty=None, bank=None, market_read=None,
                       capital=2000.0, deployment_fraction=0.90,
                       open_positions=None, quote_fetched_at=None,
                       exchange_timestamp_verified=False,
                       scenario_count=1000, horizon_bars=12,
                       seed=20261211, now=None, spot_override=None, progress_callback=None):
    """Analyze market, simulate paths, rank contracts and apply risk gates.

    Provide either option_rows (preferred: backend ranks all eligible contracts)
    or a precomputed option_candidate for controlled tests. Position count is mandatory; unknown state blocks entry. Option rows require
    verified lot/tick size and recent local fetch time. Local fetch time is not
    exchange-time proof. This function never places, modifies or cancels orders.
    """
    technical = analyze_market(candles_5m, candles_15m, candles_60m)
    if not technical.get("available"):
        return _result("NO_TRADE",
                       [technical.get("reason", "Technical analysis unavailable.")],
                       technical)
    if option_candidate is None and (option_rows is None or option_rows.empty):
        return _result("NO_TRADE", ["No option contracts were supplied."], technical)
    try:
        paths, scenario_meta = generate_paths(
            candles_5m, market=market, nifty=nifty, bank=bank,
            read=market_read, scenario_count=scenario_count,
            horizon_bars=horizon_bars, seed=seed,
            spot_override=spot_override, progress_callback=progress_callback,
        )
    except (ValueError, TypeError, ArithmeticError) as exc:
        return _result("NO_TRADE", [f"Scenario engine unavailable: {exc}"], technical)

    ranked = None
    selected_contract = None
    if option_candidate is None:
        try:
            ranked, selected = rank_option_candidates(
                paths=paths,
                spot=scenario_meta["spot"],
                option_rows=option_rows,
                horizon_bars=horizon_bars,
                budget=capital,
                deploy_pct=float(deployment_fraction) * 100.0,
                now=now,
            )
        except (ValueError, TypeError, ArithmeticError) as exc:
            return _result("NO_TRADE", [f"Option selection failed safely: {exc}"],
                           technical, scenario_meta, ranked_candidates=ranked,
                       scenario_paths=paths)
        if selected is None:
            return _result(
                "NO_TRADE",
                ["No option met the positive expected-return and 55% simulated profitable-close thresholds."],
                technical, scenario_meta, ranked_candidates=ranked,
                scenario_paths=paths,
            )
        selected_contract = selected
        option_candidate = {
            "option_type": selected["Type"],
            "premium": selected["Entry LTP"],
            "lot_size": selected["Lot size"],
            "lots": 1,
            "expected_return": selected["Expected return"],
            "profitable_probability": selected["Profit probability"],
            "exchange_timestamp": selected.get("Exchange timestamp"),
            "exchange_timestamp_verified": (
                selected.get("Exchange timestamp verified") is True
                or (type(selected.get("Exchange timestamp verified")).__name__ == "bool_" and bool(selected.get("Exchange timestamp verified")))
            ),
        }
        quote_fetched_at = quote_fetched_at or selected["Quote time"]

    if not isinstance(option_candidate, dict):
        return _result("NO_TRADE", ["Option candidate has an invalid shape."],
                       technical, scenario_meta, ranked_candidates=ranked,
                       scenario_paths=paths)
    # A healthy global stream is not enough: this exact option must have
    # its own verified, timezone-aware exchange timestamp within 30 seconds.
    option_tick_verified = _verified_fresh_option_tick(option_candidate, now=now)
    combined_exchange_verification = bool(exchange_timestamp_verified and option_tick_verified)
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
            exchange_timestamp_verified=combined_exchange_verification,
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
        return _result("NO_TRADE",
                       [f"Risk/decision validation failed safely: {exc}"],
                       technical, scenario_meta, ranked_candidates=ranked,
                       scenario_paths=paths)
    return _result(
        decision["decision"], decision["reasons"], technical, scenario_meta,
        risk=risk, selected_candidate=option_candidate,
        selected_contract=selected_contract,
        ranked_candidates=ranked, scenario_paths=paths,
    )
