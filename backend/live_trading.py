"""Fail-closed status for the real-money Angel One execution rollout.

The first broker adapter and durable coordinator exist on this branch, but the
full execution workflow is not connected to the product UI or an always-on
worker. Live routing remains disabled until all blockers are independently
verified.
"""

LIVE_ORDER_ROUTING_ENABLED = False

LIVE_BLOCKERS = (
    "The transaction-specific order confirmation UI is not implemented.",
    "The adapter supports one-lot BUY-to-open, position-verified SELL-to-close, LIMIT modification/cancellation and broker-hosted NFO STOPLOSS_LIMIT construction. Protective-order lifecycle, OCO target management and live-account validation are not complete.",
    "The broker adapter and coordinator are not yet integrated with the AI strategy or a supervised execution worker.",
    "The user has confirmed Angel One approval for the static-IP route; runtime Zero IP egress is still checked against the configured IPv6 before each order.",
    "The new broker account snapshots and reconciliation path have unit tests but have not been exercised against the user's live Angel One account.",
    "The NSE F&O calendar currently supports 2026 only; unknown years and special sessions fail closed.",
    "Angel One stream research now validates exchange timestamps and a fresh instrument master, but the candidate is not yet connected to execution and quote/price checks must be repeated immediately before any order.",
    "The broker order book, trade book, positions, RMS, partial fills, and restart recovery need an end-to-end live-account validation.",
    "Brokerage, statutory charges, spread, slippage and realized P&L are not yet included in the end-to-end budget and risk model.",
    "The execution process is not yet a supervised, single-instance, restart-safe worker with durable local storage and tested crash recovery.",
    "Broker order-rate limits, algo tagging and product-type settings still need final account-specific compliance verification.",
    "No real-money order has been submitted by this application; do not enable unattended execution until every blocker is cleared.",
)


def live_trading_status() -> dict:
    blockers = list(LIVE_BLOCKERS)
    if not LIVE_ORDER_ROUTING_ENABLED:
        blockers.insert(0, "Live broker order routing is disabled in this build.")
    return {
        "enabled": bool(LIVE_ORDER_ROUTING_ENABLED and not blockers),
        "routing_configured": bool(LIVE_ORDER_ROUTING_ENABLED),
        "blockers": blockers,
    }


def assert_live_trading_allowed() -> None:
    status = live_trading_status()
    if not status["enabled"]:
        raise RuntimeError("Live trading is locked: " + " ".join(status["blockers"]))
