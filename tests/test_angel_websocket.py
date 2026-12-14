import struct
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.angel_websocket import (
    AngelWebSocketError, MODE_LTP, MODE_QUOTE, MODE_SNAP_QUOTE,
    build_subscription_request, parse_binary_tick,
)

IST = ZoneInfo("Asia/Kolkata")


def make_packet(mode=MODE_LTP, token="99926000", exchange=1):
    size = {MODE_LTP: 51, MODE_QUOTE: 123, MODE_SNAP_QUOTE: 379}[mode]
    packet = bytearray(size)
    packet[0] = mode
    packet[1] = exchange
    packet[2:27] = token.encode().ljust(25, b"\\x00")
    struct.pack_into("<q", packet, 27, 123456)
    struct.pack_into("<q", packet, 35, 1797242400000)
    struct.pack_into("<q", packet, 43, 2500050)
    if mode >= MODE_QUOTE:
        for offset, value in ((51, 10), (59, 2495000), (67, 100000),
                              (91, 2480000), (99, 2510000),
                              (107, 2470000), (115, 2460000)):
            struct.pack_into("<q", packet, offset, value)
        struct.pack_into("<d", packet, 75, 5000.0)
        struct.pack_into("<d", packet, 83, 4500.0)
    if mode == MODE_SNAP_QUOTE:
        struct.pack_into("<q", packet, 123, 1797242390)
        struct.pack_into("<q", packet, 131, 250000)
        struct.pack_into("<q", packet, 139, 125)
        for i in range(10):
            offset = 147 + i * 20
            struct.pack_into("<H", packet, offset, 0 if i < 5 else 1)
            struct.pack_into("<q", packet, offset + 2, 100 + i)
            struct.pack_into("<q", packet, offset + 10, 2500000 - i * 100)
            struct.pack_into("<H", packet, offset + 18, 2)
        for offset, value in ((347, 2600000), (355, 2400000),
                              (363, 3000000), (371, 2000000)):
            struct.pack_into("<q", packet, offset, value)
    return bytes(packet)


def test_builds_subscription_and_deduplicates_tokens():
    req = build_subscription_request([
        {"exchangeType": 2, "tokens": ["123", "456", "123"]},
    ], mode=MODE_SNAP_QUOTE)
    assert req["action"] == 1
    assert req["params"]["mode"] == 3
    assert req["params"]["tokenList"][0]["tokens"] == ["123", "456"]


def test_subscription_rejects_bad_exchange_and_token():
    with pytest.raises(ValueError):
        build_subscription_request([{"exchangeType": 99, "tokens": ["123"]}])
    with pytest.raises(ValueError):
        build_subscription_request([{"exchangeType": 2, "tokens": ["12A"]}])


def test_ltp_packet_parses_exchange_timestamp_and_rupee_price():
    tick = parse_binary_tick(make_packet(), received_at=datetime(2026, 12, 14, 10, 0, tzinfo=IST))
    assert tick["ltp"] == 25000.5
    assert tick["exchange_timestamp_epoch_ms"] == 1797242400000
    assert tick["exchange_time_verified"] is True
    assert tick["instrument_token"] == "99926000"


def test_quote_packet_includes_ohlc_volume_and_quantities():
    tick = parse_binary_tick(make_packet(MODE_QUOTE))
    assert tick["open"] == 24800.0
    assert tick["volume_trade_for_day"] == 100000
    assert tick["total_buy_quantity"] == 5000.0


def test_snap_quote_packet_includes_oi_and_depth():
    tick = parse_binary_tick(make_packet(MODE_SNAP_QUOTE))
    assert tick["open_interest"] == 250000
    assert len(tick["best_five"]["buy"]) == 5
    assert len(tick["best_five"]["sell"]) == 5
    assert tick["upper_circuit"] == 26000.0


def test_parser_rejects_truncated_or_unknown_packets():
    with pytest.raises(AngelWebSocketError):
        parse_binary_tick(b"short")
    packet = bytearray(make_packet())
    packet[0] = 9
    with pytest.raises(AngelWebSocketError):
        parse_binary_tick(packet)
    with pytest.raises(AngelWebSocketError):
        parse_binary_tick(make_packet()[:45])


def test_parser_rejects_invalid_token_and_price():
    packet = bytearray(make_packet())
    packet[2:27] = b"not-a-token".ljust(25, b"\\x00")
    with pytest.raises(AngelWebSocketError):
        parse_binary_tick(packet)
    packet = bytearray(make_packet())
    struct.pack_into("<q", packet, 43, 0)
    with pytest.raises(AngelWebSocketError):
        parse_binary_tick(packet)
