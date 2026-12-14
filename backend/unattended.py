"""Fail-closed readiness and account policy for unattended paper entries."""
from __future__ import annotations
from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MAX_CAPITAL = 1500.0
MAX_DEPLOYMENT_FRACTION = 0.90
MAX_OPEN_POSITIONS = 1
MAX_QUOTE_AGE_SECONDS = 30.0
MAX_SIGNAL_AGE_SECONDS = 360.0


def _finite(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} is missing or invalid.") from exc
    if not isfinite(number):
        raise ValueError(f"{label} must be finite.")
    return number


def validate_auto_paper_config(*, capital, lot_size, risk_pct, daily_loss_pct, costs_bps):
    cap = _finite(capital, "Capital")
    lot = _finite(lot_size, "Lot size")
    risk = _finite(risk_pct, "Risk percentage")
    daily = _finite(daily_loss_pct, "Daily loss percentage")
    costs = _finite(costs_bps, "Estimated costs")
    if not 0 < cap <= MAX_CAPITAL:
        raise ValueError("Paper capital must be positive and cannot exceed ₹1,500.")
    if lot <= 0 or not lot.is_integer():
        raise ValueError("Lot size must be a verified positive whole number.")
    if not 0.1 <= risk <= 2.0:
        raise ValueError("Per-trade risk must be between 0.1% and 2%.")
    if not 0.5 <= daily <= 5.0:
        raise ValueError("Daily loss stop must be between 0.5% and 5%.")
    if not 0 <= costs <= 100:
        raise ValueError("Estimated trading costs must be between 0 and 100 bps.")
    return {"capital": cap, "lot_size": int(lot), "risk_pct": risk,
            "daily_loss_pct": daily, "costs_bps": costs,
            "max_deployment": cap * MAX_DEPLOYMENT_FRACTION}


def _timestamp_issue(value, now, label, max_age):
    if value is None:
        return f"{label} timestamp is missing."
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=IST)
        current = now or datetime.now(IST)
        if current.tzinfo is None:
            current = current.replace(tzinfo=IST)
        age = (current.astimezone(IST) - stamp.astimezone(IST)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return f"{label} timestamp is invalid."
    if age < -2 or age > max_age:
        return f"{label} timestamp is future-dated or stale."
    return None


def evaluate_unattended_entry_readiness(
    *, capital, deployment_fraction=MAX_DEPLOYMENT_FRACTION,
    paper_only=True, kill_switch_active=False,
    exchange_timestamp_verified=False, quote_timestamp=None,
    signal_timestamp=None, positions_verified=False, open_positions=None,
    orders_verified=False, pending_orders=None, session_verified=False,
    holiday_calendar_verified=False, durable_storage_verified=False,
    single_worker_lock_acquired=False, now=None,
):
    """READY only if all required evidence for a new unattended paper entry exists."""
    reasons = []
    try:
        cap = _finite(capital, "Capital")
        deploy = _finite(deployment_fraction, "Deployment fraction")
        if not 0 < cap <= MAX_CAPITAL:
            reasons.append("Capital exceeds the ₹1,500 paper-only limit or is invalid.")
        if not 0 < deploy <= MAX_DEPLOYMENT_FRACTION:
            reasons.append("Deployment fraction must be positive and no greater than 90%.")
    except ValueError as exc:
        reasons.append(str(exc))
    if not paper_only:
        reasons.append("Only paper trading is permitted.")
    if kill_switch_active:
        reasons.append("Kill switch is active.")
    if not exchange_timestamp_verified:
        reasons.append("Exchange timestamps are not independently verified.")
    for issue in (
        _timestamp_issue(quote_timestamp, now, "Option quote", MAX_QUOTE_AGE_SECONDS),
        _timestamp_issue(signal_timestamp, now, "Underlying signal", MAX_SIGNAL_AGE_SECONDS),
    ):
        if issue:
            reasons.append(issue)
    if not positions_verified:
        reasons.append("Position snapshot is not verified.")
    try:
        count = _finite(open_positions, "Open-position count")
        if not count.is_integer() or count < 0:
            raise ValueError
        if count >= MAX_OPEN_POSITIONS:
            reasons.append("An open position already exists; new entries are blocked.")
    except (TypeError, ValueError, OverflowError):
        reasons.append("Open-position count is unknown or invalid.")
    if not orders_verified:
        reasons.append("Order-book snapshot is not verified.")
    try:
        pending = _finite(pending_orders, "Pending-order count")
        if not pending.is_integer() or pending < 0:
            raise ValueError
        if pending > 0:
            reasons.append("Pending or uncertain orders exist; reconcile before entry.")
    except (TypeError, ValueError, OverflowError):
        reasons.append("Pending-order count is unknown or invalid.")
    if not session_verified:
        reasons.append("Current exchange trading session is not verified.")
    if not holiday_calendar_verified:
        reasons.append("NSE holiday/special-session calendar is not verified.")
    if not durable_storage_verified:
        reasons.append("Trade ledger is not confirmed durable across restarts.")
    if not single_worker_lock_acquired:
        reasons.append("Exclusive worker lock is not held.")
    return {"ready": not reasons, "status": "READY" if not reasons else "BLOCKED",
            "reasons": list(dict.fromkeys(reasons))}
