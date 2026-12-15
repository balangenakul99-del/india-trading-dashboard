"""Fail-closed gate for real-money broker execution.

This project currently has no live order adapter. This module deliberately keeps
live routing disabled until technical, broker, infrastructure and regulatory
preconditions have been independently implemented and validated.
"""

LIVE_ORDER_ROUTING_ENABLED = False

LIVE_BLOCKERS = (
    "This repository has no broker place/modify/cancel order adapter; the current Angel One connection is read-only.",
    "Angel One requires API order requests to originate from the registered static IP for static-IP-based API keys (effective 1 April 2026); the current Streamlit Cloud deployment has no verified registered egress IP.",
    "The account's registered static IP and the actual execution host have not been verified. A changing mobile-data IP is not a substitute.",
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
