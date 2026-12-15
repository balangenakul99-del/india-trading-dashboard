"""Thread-safe, session-scoped Angel One read-only WebSocket stream manager.

The manager owns one WebSocket reader thread and an in-memory latest-tick cache.
It deliberately exposes no broker order methods and persists no credentials/ticks.
"""
from __future__ import annotations

import threading
from collections import defaultdict, deque
from datetime import datetime
from zoneinfo import ZoneInfo

from backend.angel_websocket import AngelOneWebSocketClient, MODE_QUOTE

IST = ZoneInfo("Asia/Kolkata")


def classify_tick_freshness(tick, *, now=None, max_age_seconds=30, future_tolerance_seconds=2):
    """Return (label, age_seconds); fail closed for invalid, stale or future timestamps."""
    now = now or datetime.now(IST)
    try:
        stamp = datetime.fromisoformat(str(tick["exchange_timestamp"]))
        if stamp.tzinfo is None:
            return "INVALID", None
        age = (now.astimezone(IST) - stamp.astimezone(IST)).total_seconds()
    except (KeyError, TypeError, ValueError):
        return "INVALID", None
    if age < -future_tolerance_seconds:
        return "FUTURE", age
    if age > max_age_seconds:
        return "STALE", age
    return "FRESH", age


class AngelOneStreamManager:
    """One session's read-only stream; safe snapshots for Streamlit reruns."""

    def __init__(self):
        self._lock = threading.RLock()
        self._client = None
        self._thread = None
        self._ticks = {}
        self._tick_history = defaultdict(lambda: deque(maxlen=30000))
        self._subscriptions = set()
        self._status = "disconnected"
        self._status_detail = "Not connected."
        self._started_at = None

    def start(self, *, api_key, client_code, jwt_token, feed_token, token_groups):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._ticks = {}
            self._tick_history.clear()
            self._subscriptions = {
                (int(group["exchangeType"]), str(token))
                for group in token_groups for token in group.get("tokens", [])
            }
            self._status = "connecting"
            self._status_detail = "Opening Angel One read-only market-data stream."
            self._started_at = datetime.now(IST).isoformat()

            def on_tick(tick):
                key = (int(tick["exchange_type"]), str(tick["instrument_token"]))
                with self._lock:
                    if key in self._subscriptions:
                        safe_tick = dict(tick)
                        self._ticks[key] = safe_tick
                        self._tick_history[key].append(safe_tick)

            def on_status(status, detail=None):
                # Do not forward raw exception details or authentication material to UI.
                safe = {
                    "connecting": "Connecting to Angel One.",
                    "connected": "Subscription sent; heartbeat active.",
                    "closed": "WebSocket closed.",
                    "stopped": "WebSocket stopped.",
                    "error": "WebSocket reported an error. Reconnect and check broker access.",
                    "heartbeat_error": "Heartbeat failed; stream may disconnect.",
                    "control": "Broker control message received.",
                }
                with self._lock:
                    self._status = status
                    self._status_detail = safe.get(status, "Stream status updated.")

            client = AngelOneWebSocketClient(
                api_key=api_key, client_code=client_code,
                jwt_token=jwt_token, feed_token=feed_token,
                token_groups=token_groups, mode=MODE_QUOTE,
                on_tick=on_tick, on_status=on_status,
            )
            self._client = client

            def runner():
                try:
                    client.run_forever()
                except Exception as exc:
                    with self._lock:
                        self._status = "error"
                        self._status_detail = f"Stream stopped ({type(exc).__name__})."
                finally:
                    with self._lock:
                        if self._status not in ("error", "closed"):
                            self._status = "stopped"
                            self._status_detail = "Stream stopped."

            self._thread = threading.Thread(
                target=runner, name="india-trading-angel-stream", daemon=True
            )
            self._thread.start()
            return True

    def subscribe(self, token_groups, *, mode=MODE_QUOTE):
        """Add validated tokens to the active stream; returns False if not connected."""
        from backend.angel_websocket import build_subscription_request
        build_subscription_request(token_groups, mode=mode)
        with self._lock:
            client = self._client
            thread_alive = bool(self._thread and self._thread.is_alive())
            new_keys = {
                (int(group["exchangeType"]), str(token))
                for group in token_groups for token in group.get("tokens", [])
            }
            if not client or not thread_alive:
                return False
            pending_groups = []
            for group in token_groups:
                exchange_type = int(group["exchangeType"])
                pending = [str(token) for token in group.get("tokens", [])
                           if (exchange_type, str(token)) not in self._subscriptions]
                if pending:
                    pending_groups.append({"exchangeType": exchange_type, "tokens": pending})
            if not pending_groups:
                return True
            if len(self._subscriptions | new_keys) > 1000:
                raise ValueError("Combined stream subscriptions exceed the 1,000-token limit.")
            sent = client.subscribe(pending_groups, mode=mode)
            if sent:
                self._subscriptions.update(new_keys)
            return sent

    def stop(self):
        with self._lock:
            client = self._client
            thread = self._thread
        if client is not None:
            client.close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)
        with self._lock:
            self._status = "disconnected"
            self._status_detail = "Disconnected by user."
            self._client = None
            self._thread = None

    def tick_history(self, exchange_type, token):
        """Return a bounded copy of exchange-time ticks for one subscribed instrument."""
        key = (int(exchange_type), str(token))
        with self._lock:
            return [dict(tick) for tick in self._tick_history.get(key, ())]

    def snapshot(self):
        with self._lock:
            return {
                "status": self._status,
                "status_detail": self._status_detail,
                "started_at": self._started_at,
                "ticks": [dict(tick) for tick in self._ticks.values()],
                "thread_alive": bool(self._thread and self._thread.is_alive()),
            }
