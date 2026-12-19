"""Pure validation helpers for read-only Angel One account snapshots."""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
TERMINAL_ORDER_STATES = frozenset({
    "complete", "completed", "filled", "cancelled", "canceled", "rejected",
})


def summarize_account_snapshot(snapshot: dict, *, now=None, max_age_seconds=30.0) -> dict:
    """Validate snapshot shape/freshness and summarize NFO exposure and cash."""
    if not isinstance(snapshot, dict):
        raise ValueError("Angel One account snapshot is missing or invalid.")
    try:
        captured_at = datetime.fromisoformat(str(snapshot["captured_at"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Angel One account snapshot timestamp is invalid.") from exc
    if captured_at.tzinfo is None:
        raise ValueError("Angel One account snapshot timestamp must be timezone-aware.")
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        raise ValueError("Current time must be timezone-aware.")
    age = (current.astimezone(IST) - captured_at.astimezone(IST)).total_seconds()
    if age < -2 or age > max_age_seconds:
        raise ValueError("Angel One account snapshot is stale or from the future.")

    orders = snapshot.get("orders")
    positions = snapshot.get("positions")
    rms = snapshot.get("rms")
    if not isinstance(orders, list) or not isinstance(positions, list) or not isinstance(rms, dict):
        raise ValueError("Angel One account snapshot is incomplete.")

    open_positions = []
    for row in positions:
        if not isinstance(row, dict):
            raise ValueError("Angel One position snapshot contains an invalid row.")
        if str(row.get("exchange", "")).upper() != "NFO":
            continue
        try:
            net_quantity = float(row.get("netqty") or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Angel One NFO position quantity is invalid.") from exc
        if not math.isfinite(net_quantity):
            raise ValueError("Angel One NFO position quantity is not finite.")
        if net_quantity != 0:
            open_positions.append(row)

    pending_orders = []
    for row in orders:
        if not isinstance(row, dict):
            raise ValueError("Angel One order snapshot contains an invalid row.")
        if str(row.get("exchange", "")).upper() != "NFO":
            continue
        status = str(row.get("orderstatus") or row.get("status") or "").strip().lower()
        if status not in TERMINAL_ORDER_STATES:
            pending_orders.append(row)

    try:
        available_cash = float(rms.get("availablecash"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Angel One RMS available cash is missing or invalid.") from exc
    if not math.isfinite(available_cash) or available_cash < 0:
        raise ValueError("Angel One RMS available cash is invalid.")

    return {
        "captured_at": captured_at.astimezone(IST).isoformat(),
        "age_seconds": age,
        "open_positions": open_positions,
        "pending_orders": pending_orders,
        "available_cash": available_cash,
    }
