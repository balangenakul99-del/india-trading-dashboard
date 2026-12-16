"""Fail-closed gate for real-money broker execution.

This project currently has no live order adapter. This module deliberately keeps
live routing disabled until technical, broker, infrastructure and regulatory
preconditions have been independently implemented and validated.
"""

LIVE_ORDER_ROUTING_ENABLED = False

LIVE_BLOCKERS = (
    "This repository has no broker place/modify/cancel order adapter; the current Angel One connection is read-only.",
    "The Zero IP HTTPS CONNECT transport scaffold is present, but a real proxy CONNECT/TLS probe and egress-IPv6 identity check have not yet been completed; its selected IPv6 must exactly match the address registered on this SmartAPI app.",
    "The registered Angel One IPv6 and Zero IP egress identity have not yet been independently verified end-to-end.",
    "Exchange-timestamp-verified completed signal candles are not yet the strategy input; current strategy context still uses Yahoo historical candles.",
    "A derivatives-specific NSE trading-session, holiday and special-session calendar is not integrated or verified at runtime.",
    "Broker positions, RMS/margin data, order book and trade book are not reconciled before each decision.",
    "A durable, restart-safe live order, acknowledgement, partial-fill and execution ledger is not implemented.",
    "A single-instance worker lock, crash recovery, stale-order recovery and independent kill switch are not complete.",
    "Live order sizing, available-margin checks, price collars, tick-size validation, idempotency and uncertain-submit recovery are not implemented or validated.",
    "Current deployment is a session-based Streamlit app, not a supervised always-on execution worker with verified durable storage.",
    "Algo order compliance controls (including permitted order types, order-rate limits, and required hosting/registration conditions) have not been assessed for this account and deployment.",
    "Live-mode activation, explicit per-order confirmation, and a tested emergency-disable workflow are not implemented.",
)


def live_trading_status() -> dict:
    blockers = list(LIVE_BLOCKERS)
    if not LIVE_ORDER_ROUTING_ENABLED:
        blockers.insert(0, "Live broker order routing is disabled in this build.")
    return {"enabled": False, "blockers": blockers}


def assert_live_trading_allowed() -> None:
    status = live_trading_status()
    if not status["enabled"]:
        raise RuntimeError("Live trading is locked: " + " ".join(status["blockers"]))
