"""Fail-closed gate for any future real-money broker execution.

This module intentionally contains no order-placement API call. Live routing stays
locked until verified market data, session, account reconciliation, durable state,
worker exclusivity and explicit user activation have all been implemented and tested.
"""

LIVE_ORDER_ROUTING_ENABLED = False

LIVE_BLOCKERS = (
    "Exchange-timestamp-verified signal candles are not yet the strategy input.",
    "NSE trading session, holiday and special-session verification is not implemented.",
    "Broker positions and pending orders are not reconciled before every decision.",
    "A durable, restart-safe live order and fill ledger is not implemented.",
    "A single-instance worker lock, crash recovery and independent kill switch are not complete.",
    "Live order sizing, margin checks, price collars, idempotency and fill-state handling are not validated.",
    "A separate live-mode activation and per-order confirmation policy has not been completed.",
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
