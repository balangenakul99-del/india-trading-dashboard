"""Fail-closed risk policy for paper-only long index-option trades."""
from datetime import datetime, time
from math import isfinite
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_CAPITAL = 1500.0
MAX_DEPLOYMENT_FRACTION = 0.90
MAX_OPEN_POSITIONS = 1
MAX_LOTS_PER_ENTRY = 1
MAX_LOCAL_QUOTE_AGE_SECONDS = 30.0


def _number(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} is missing or invalid.")
    if not isfinite(number):
        raise ValueError(f"{label} is not finite.")
    return number


def _positive_integer(value, label):
    number = _number(value, label)
    if number <= 0 or not number.is_integer():
        raise ValueError(f"{label} must be a verified positive whole number.")
    return int(number)


def validate_paper_entry(*, capital=DEFAULT_CAPITAL,
                         deployment_fraction=MAX_DEPLOYMENT_FRACTION,
                         premium=None, lot_size=None, lots=1,
                         open_positions=None, quote_fetched_at=None,
                         exchange_timestamp_verified=False, now=None,
                         is_paper=True):
    """Validate an entry; never places an order. Missing evidence blocks entry.

    Local API fetch time is not proof of exchange freshness. The caller must
    independently verify an exchange timestamp before automated execution.
    """
    reasons = []
    try:
        cap = _number(capital, "Simulation capital")
        deploy = _number(deployment_fraction, "Deployment fraction")
    except ValueError as exc:
        cap, deploy = 0.0, 0.0
        reasons.append(str(exc))
    if not is_paper:
        reasons.append("Only paper trading is permitted.")
    if cap <= 0 or cap > DEFAULT_CAPITAL + 1e-9:
        reasons.append(f"Capital must be positive and cannot exceed ₹{DEFAULT_CAPITAL:.0f}.")
    if not 0 < deploy <= MAX_DEPLOYMENT_FRACTION:
        reasons.append("Deployment fraction must be greater than zero and at most 90%.")
    max_premium = max(0.0, cap * min(max(deploy, 0.0), MAX_DEPLOYMENT_FRACTION))
    try:
        price = _number(premium, "Option premium")
        units = _positive_integer(lot_size, "Verified contract lot size")
        lot_count = _positive_integer(lots, "Lot count")
        if price <= 0:
            reasons.append("Option premium must be positive.")
        if lot_count != MAX_LOTS_PER_ENTRY:
            reasons.append("Entry is restricted to exactly one lot.")
        if price > 0 and price * units > max_premium + 1e-9:
            reasons.append(f"One-lot premium ₹{price * units:,.2f} exceeds the ₹{max_premium:,.2f} deployment cap.")
    except ValueError as exc:
        reasons.append(str(exc))
    try:
        position_value = _number(open_positions, "Open-position count")
        if not position_value.is_integer():
            raise ValueError
        positions = int(position_value)
        if positions < 0:
            raise ValueError
        if positions >= MAX_OPEN_POSITIONS:
            reasons.append("An open paper position already exists; no additional position is allowed.")
    except (ValueError, TypeError, OverflowError):
        reasons.append("Open-position count is invalid.")
    if not exchange_timestamp_verified:
        reasons.append("Exchange timestamp is not verified; LTP polling time alone cannot authorise an automated entry.")
    if quote_fetched_at is None:
        reasons.append("No quote fetch timestamp is available.")
    else:
        try:
            stamp = quote_fetched_at
            if not isinstance(stamp, datetime):
                stamp = datetime.fromisoformat(str(stamp))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=IST)
            current = now or datetime.now(IST)
            if current.tzinfo is None:
                current = current.replace(tzinfo=IST)
            age = (current - stamp).total_seconds()
            if age < -2 or age > MAX_LOCAL_QUOTE_AGE_SECONDS:
                reasons.append("Quote fetch timestamp is stale or in the future.")
        except (TypeError, ValueError):
            reasons.append("Quote fetch timestamp is invalid.")
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    local_time = current.astimezone(IST).time().replace(tzinfo=None)
    if current.astimezone(IST).weekday() >= 5 or not (time(9, 15) <= local_time <= time(15, 30)):
        reasons.append("Outside the regular NSE weekday session; entries are paused.")
    return {"allowed": not reasons, "reasons": reasons, "max_premium": max_premium}
