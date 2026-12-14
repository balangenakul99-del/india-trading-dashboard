"""Angel One SmartAPI WebSocket 2.0 read-only market-data protocol.

This module deliberately contains no order-placement, modification or cancellation
code. It parses documented little-endian binary packets and can run a blocking
WebSocket reader for a separate local worker. It does not persist credentials.
"""
from __future__ import annotations

import json
import struct
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
WEBSOCKET_URL = "wss://smartapisocket.angelone.in/smart-stream"
MODE_LTP = 1
MODE_QUOTE = 2
MODE_SNAP_QUOTE = 3
MAX_SUBSCRIPTIONS = 1000
EXCHANGE_NAMES = {
    1: "NSE_CM", 2: "NSE_FO", 3: "BSE_CM", 4: "BSE_FO",
    5: "MCX_FO", 7: "NCX_FO", 13: "CDS_FO",
}


class AngelWebSocketError(RuntimeError):
    """Raised when the Angel One stream packet or configuration is invalid."""


def build_subscription_request(token_groups, *, mode=MODE_SNAP_QUOTE, correlation_id="ITD0000001"):
    """Build a validated SmartAPI WebSocket 2.0 subscribe message.

    token_groups: iterable of {"exchangeType": int, "tokens": [str, ...]}.
    """
    if mode not in (MODE_LTP, MODE_QUOTE, MODE_SNAP_QUOTE):
        raise ValueError("Subscription mode must be LTP(1), QUOTE(2), or SNAP_QUOTE(3).")
    if not isinstance(correlation_id, str) or not correlation_id or len(correlation_id) > 20:
        raise ValueError("A short non-empty correlation ID is required.")
    groups = []
    seen = set()
    for group in token_groups:
        if not isinstance(group, dict):
            raise ValueError("Each token group must be a mapping.")
        exchange_type = group.get("exchangeType")
        if exchange_type not in EXCHANGE_NAMES:
            raise ValueError("Unsupported Angel One exchange type.")
        tokens = []
        for raw in group.get("tokens", []):
            token = str(raw).strip()
            if not token or not token.isdigit():
                raise ValueError("Instrument tokens must contain digits only.")
            key = (exchange_type, token, mode)
            if key not in seen:
                seen.add(key)
                tokens.append(token)
        if tokens:
            groups.append({"exchangeType": exchange_type, "tokens": tokens})
    if not seen:
        raise ValueError("At least one valid instrument token is required.")
    if len(seen) > MAX_SUBSCRIPTIONS:
        raise ValueError("SmartAPI subscription quota of 1,000 token/mode subscriptions exceeded.")
    return {
        "correlationID": correlation_id,
        "action": 1,
        "params": {"mode": mode, "tokenList": groups},
    }


def _unpack(fmt, packet, start, end):
    try:
        return struct.unpack("<" + fmt, packet[start:end])[0]
    except struct.error as exc:
        raise AngelWebSocketError("Angel One returned a truncated or malformed binary packet.") from exc


def _price(raw):
    value = raw / 100.0
    if value <= 0:
        raise AngelWebSocketError("Angel One packet contains a non-positive last traded price.")
    return value


def _parse_best_five(packet):
    if len(packet) < 200:
        raise AngelWebSocketError("Angel One best-five quote section is incomplete.")
    sides = {"buy": [], "sell": []}
    for offset in range(0, 200, 20):
        row = packet[offset:offset + 20]
        flag = struct.unpack("<H", row[0:2])[0]
        quantity = struct.unpack("<q", row[2:10])[0]
        price_raw = struct.unpack("<q", row[10:18])[0]
        orders = struct.unpack("<H", row[18:20])[0]
        if flag not in (0, 1):
            raise AngelWebSocketError("Angel One best-five quote contains an unknown side flag.")
        sides["buy" if flag == 0 else "sell"].append({
            "quantity": quantity, "price": price_raw / 100.0, "orders": orders,
        })
    return sides


def parse_binary_tick(packet, *, received_at=None):
    """Parse Angel One LTP/QUOTE/SNAP_QUOTE binary packets.

    Prices are converted from paise to rupees. Exchange time is retained separately
    from local receive time and converted from epoch milliseconds to IST.
    """
    if not isinstance(packet, (bytes, bytearray, memoryview)):
        raise TypeError("WebSocket tick must be bytes.")
    packet = bytes(packet)
    if len(packet) < 51:
        raise AngelWebSocketError("Angel One LTP packet is shorter than 51 bytes.")

    mode = packet[0]
    exchange_type = packet[1]
    if mode not in (MODE_LTP, MODE_QUOTE, MODE_SNAP_QUOTE):
        raise AngelWebSocketError(f"Unsupported WebSocket subscription mode: {mode}.")
    required = {MODE_LTP: 51, MODE_QUOTE: 123, MODE_SNAP_QUOTE: 379}[mode]
    if len(packet) < required:
        raise AngelWebSocketError(f"Angel One mode {mode} packet is truncated.")

    token = packet[2:27].split(b"\x00", 1)[0].decode("ascii", errors="strict").strip()
    if not token or not token.isdigit():
        raise AngelWebSocketError("Angel One packet has an invalid instrument token.")
    if exchange_type not in EXCHANGE_NAMES:
        raise AngelWebSocketError("Angel One packet has an unknown exchange type.")

    sequence = _unpack("q", packet, 27, 35)
    exchange_ms = _unpack("q", packet, 35, 43)
    ltp = _price(_unpack("q", packet, 43, 51))
    if exchange_ms <= 0:
        raise AngelWebSocketError("Angel One packet has an invalid exchange timestamp.")
    exchange_time = datetime.fromtimestamp(exchange_ms / 1000, tz=timezone.utc).astimezone(IST)
    received = received_at or datetime.now(IST)
    if received.tzinfo is None:
        raise ValueError("received_at must be timezone-aware.")

    result = {
        "source": "Angel One SmartAPI WebSocket 2.0",
        "subscription_mode": mode,
        "exchange": EXCHANGE_NAMES[exchange_type],
        "exchange_type": exchange_type,
        "instrument_token": token,
        "sequence_number": sequence,
        "ltp": ltp,
        "exchange_timestamp": exchange_time.isoformat(),
        "exchange_timestamp_epoch_ms": exchange_ms,
        "received_at": received.astimezone(IST).isoformat(),
        "exchange_time_verified": True,
    }
    if mode in (MODE_QUOTE, MODE_SNAP_QUOTE):
        result.update({
            "last_traded_quantity": _unpack("q", packet, 51, 59),
            "average_traded_price": _unpack("q", packet, 59, 67) / 100.0,
            "volume_trade_for_day": _unpack("q", packet, 67, 75),
            "total_buy_quantity": _unpack("d", packet, 75, 83),
            "total_sell_quantity": _unpack("d", packet, 83, 91),
            "open": _unpack("q", packet, 91, 99) / 100.0,
            "high": _unpack("q", packet, 99, 107) / 100.0,
            "low": _unpack("q", packet, 107, 115) / 100.0,
            "previous_close": _unpack("q", packet, 115, 123) / 100.0,
        })
    if mode == MODE_SNAP_QUOTE:
        result.update({
            "last_traded_timestamp_epoch_s": _unpack("q", packet, 123, 131),
            "open_interest": _unpack("q", packet, 131, 139),
            "oi_change_percent_raw": _unpack("q", packet, 139, 147),
            "best_five": _parse_best_five(packet[147:347]),
            "upper_circuit": _unpack("q", packet, 347, 355) / 100.0,
            "lower_circuit": _unpack("q", packet, 355, 363) / 100.0,
            "fifty_two_week_high": _unpack("q", packet, 363, 371) / 100.0,
            "fifty_two_week_low": _unpack("q", packet, 371, 379) / 100.0,
        })
    return result


class AngelOneWebSocketClient:
    """Blocking, read-only WebSocket reader; run inside a dedicated worker thread.

    The caller owns lifecycle/reconnect policy and must never use this connection
    to submit orders. Callbacks receive parsed tick dictionaries or status strings.
    """
    def __init__(self, *, api_key, client_code, jwt_token, feed_token,
                 token_groups, mode=MODE_SNAP_QUOTE, on_tick=None, on_status=None):
        values = (api_key, client_code, jwt_token, feed_token)
        if not all(str(value or "").strip() for value in values):
            raise ValueError("API key, client code, JWT token and feed token are required.")
        self._headers = {
            "Authorization": str(jwt_token),
            "x-api-key": str(api_key),
            "x-client-code": str(client_code),
            "x-feed-token": str(feed_token),
        }
        self._request = build_subscription_request(token_groups, mode=mode)
        self._on_tick = on_tick or (lambda tick: None)
        self._on_status = on_status or (lambda status, detail=None: None)
        self._app = None
        self._send_lock = threading.Lock()
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread = None

    def subscribe(self, token_groups, *, mode=MODE_QUOTE, correlation_id="ITDOPT0001"):
        """Subscribe additional tokens on an already-open socket; no order actions."""
        request = build_subscription_request(token_groups, mode=mode, correlation_id=correlation_id)
        with self._send_lock:
            app = self._app
            socket = getattr(app, "sock", None) if app is not None else None
            if socket is None or not getattr(socket, "connected", False):
                return False
            socket.send(json.dumps(request))
        return True

    def close(self):
        """Close an active WebSocket connection, if one exists."""
        self._heartbeat_stop.set()
        if self._app is not None:
            self._app.close()

    def run_forever(self):
        """Connect and block until close() is called or the connection ends."""
        try:
            import websocket
        except ImportError as exc:
            raise RuntimeError("Install websocket-client to use Angel One streaming.") from exc

        def heartbeat(ws):
            # SmartAPI documents an application-level text ping heartbeat.
            while not self._heartbeat_stop.wait(25):
                try:
                    ws.send("ping")
                except Exception as exc:
                    self._on_status("heartbeat_error", str(exc)[:180])
                    break

        def opened(ws):
            ws.send(json.dumps(self._request))
            self._heartbeat_stop.clear()
            self._heartbeat_thread = threading.Thread(
                target=heartbeat, args=(ws,), name="angel-ws-heartbeat", daemon=True
            )
            self._heartbeat_thread.start()
            self._on_status("connected", "Subscription sent; application heartbeat enabled.")

        def message(ws, payload):
            if isinstance(payload, (bytes, bytearray)):
                self._on_tick(parse_binary_tick(payload))
            else:
                # Text frames are control/error messages, never market ticks.
                self._on_status("control", str(payload)[:300])

        def error(ws, exc):
            self._heartbeat_stop.set()
            self._on_status("error", str(exc)[:300])

        def closed(ws, status_code, message_text):
            self._heartbeat_stop.set()
            self._on_status("closed", f"{status_code}: {message_text}")

        self._app = websocket.WebSocketApp(
            WEBSOCKET_URL, header=self._headers, on_open=opened,
            on_message=message, on_error=error, on_close=closed,
        )
        self._on_status("connecting", "Opening Angel One market-data stream.")
        self._app.run_forever()
        self._heartbeat_stop.set()
        self._on_status("stopped", "WebSocket connection ended.")
