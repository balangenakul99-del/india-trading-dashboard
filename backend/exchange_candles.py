"""Exchange-time 5-minute OHLCV candles built only from verified Angel One ticks.

This module is intentionally independent of strategy and broker execution. It never
fills missing bars, never promotes Yahoo data to verified data, and never exposes
the still-forming interval as a completed candle.
"""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta
from threading import RLock
from zoneinfo import ZoneInfo

import pandas as pd

from backend.angel_stream import classify_tick_freshness

IST = ZoneInfo("Asia/Kolkata")


class ExchangeCandleAggregator:
    """Bounded, thread-safe exchange-timestamp tick buffer and candle builder."""

    def __init__(self, *, interval_minutes=5, max_ticks_per_token=30000,
                 max_age_seconds=30, future_tolerance_seconds=2):
        if not isinstance(interval_minutes, int) or interval_minutes <= 0:
            raise ValueError("interval_minutes must be a positive integer.")
        if not isinstance(max_ticks_per_token, int) or max_ticks_per_token < 100:
            raise ValueError("max_ticks_per_token must be at least 100.")
        self.interval = timedelta(minutes=interval_minutes)
        self.interval_minutes = interval_minutes
        self.max_ticks_per_token = max_ticks_per_token
        self.max_age_seconds = max_age_seconds
        self.future_tolerance_seconds = future_tolerance_seconds
        self._lock = RLock()
        self._ticks = defaultdict(lambda: deque(maxlen=self.max_ticks_per_token))
        self._last_exchange_ms = {}
        self._seen = defaultdict(set)

    @staticmethod
    def _key(tick):
        exchange = int(tick["exchange_type"])
        token = str(tick["instrument_token"])
        if not token.isdigit():
            raise ValueError("Instrument token must contain digits only.")
        return exchange, token

    def add_tick(self, tick, *, now=None):
        """Add a tick; return False for invalid, stale, future, duplicate or out-of-order data."""
        if not isinstance(tick, dict):
            return False
        try:
            if tick.get("exchange_time_verified") is not True:
                return False
            key = self._key(tick)
            stamp_ms = int(tick["exchange_timestamp_epoch_ms"])
            price = float(tick["ltp"])
            sequence = int(tick["sequence_number"])
            stamp = datetime.fromtimestamp(stamp_ms / 1000, tz=IST)
            supplied_stamp = datetime.fromisoformat(
                str(tick["exchange_timestamp"]).replace("Z", "+00:00")
            )
            if supplied_stamp.tzinfo is None:
                return False
            supplied_ms = int(supplied_stamp.timestamp() * 1000)
            if abs(supplied_ms - stamp_ms) > 1:
                return False
            if stamp_ms <= 0 or price <= 0 or sequence < 0:
                return False
            freshness, _ = classify_tick_freshness(
                tick, now=now, max_age_seconds=self.max_age_seconds,
                future_tolerance_seconds=self.future_tolerance_seconds,
            )
            if freshness != "FRESH":
                return False
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return False

        identity = (stamp_ms, sequence)
        with self._lock:
            last_ms = self._last_exchange_ms.get(key)
            if last_ms is not None and stamp_ms < last_ms:
                return False
            if identity in self._seen[key]:
                return False
            volume = tick.get("volume_trade_for_day")
            try:
                volume = int(volume) if volume is not None else None
                if volume is not None and volume < 0:
                    volume = None
            except (TypeError, ValueError, OverflowError):
                volume = None
            self._ticks[key].append({
                "exchange_type": key[0], "instrument_token": key[1],
                "timestamp": stamp, "timestamp_ms": stamp_ms,
                "sequence_number": sequence, "ltp": price,
                "cumulative_volume": volume,
            })
            self._last_exchange_ms[key] = stamp_ms
            self._seen[key].add(identity)
            # Keep duplicate tracking bounded with the same horizon as tick history.
            if len(self._seen[key]) > self.max_ticks_per_token:
                retained = {(item["timestamp_ms"], item["sequence_number"])
                            for item in self._ticks[key]}
                self._seen[key].intersection_update(retained)
            return True

    def add_ticks(self, ticks, *, now=None):
        accepted = 0
        for tick in ticks or []:
            accepted += int(self.add_tick(tick, now=now))
        return accepted

    def tick_history(self, exchange_type, token):
        key = (int(exchange_type), str(token))
        with self._lock:
            return [dict(item) for item in self._ticks.get(key, ())]

    def completed_bars(self, exchange_type, token, *, now=None):
        """Return completed OHLCV bars as a timezone-aware DataFrame indexed in IST."""
        now = now or datetime.now(IST)
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware.")
        now = now.astimezone(IST)
        ticks = self.tick_history(exchange_type, token)
        columns = ["Open", "High", "Low", "Close", "Volume"]
        if not ticks:
            return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz=IST, name="Datetime"))

        buckets = defaultdict(list)
        for tick in ticks:
            stamp = tick["timestamp"]
            minute = (stamp.minute // self.interval_minutes) * self.interval_minutes
            start = stamp.replace(minute=minute, second=0, microsecond=0)
            end = start + self.interval
            if end <= now:
                buckets[start].append(tick)

        rows = []
        previous_cumulative = None
        previous_start = None
        for start in sorted(buckets):
            items = sorted(buckets[start], key=lambda item: (item["timestamp_ms"], item["sequence_number"]))
            prices = [item["ltp"] for item in items]
            cumulative = [item["cumulative_volume"] for item in items
                          if item["cumulative_volume"] is not None]
            current_cumulative = cumulative[-1] if cumulative else None
            volume = 0
            if current_cumulative is not None:
                # A cumulative daily-volume delta is attributable to this bar
                # only when the immediately preceding interval was observed.
                # After a gap, reset the baseline instead of assigning several
                # missing intervals' volume to one candle.
                contiguous = previous_start is not None and start - previous_start == self.interval
                if contiguous and previous_cumulative is not None and current_cumulative >= previous_cumulative:
                    volume = current_cumulative - previous_cumulative
                previous_cumulative = current_cumulative
            else:
                previous_cumulative = None
            previous_start = start
            rows.append((start, prices[0], max(prices), min(prices), prices[-1], volume))

        if not rows:
            return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz=IST, name="Datetime"))
        frame = pd.DataFrame(
            [(o, h, l, c, v) for _, o, h, l, c, v in rows],
            index=pd.DatetimeIndex([start for start, *_ in rows], name="Datetime"),
            columns=columns,
        )
        frame.index = frame.index.tz_convert(IST)
        return frame.astype({"Open": float, "High": float, "Low": float,
                             "Close": float, "Volume": "int64"})
