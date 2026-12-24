"""Durable execution safety primitives. No broker order submission is implemented here.

This module records order intent/state, verified broker observations and a persistent
kill switch. It deliberately cannot send, modify or cancel broker orders.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


ORDER_STATES = {
    "CREATED", "SUBMITTING", "ACKNOWLEDGED", "PARTIALLY_FILLED",
    "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "UNKNOWN", "CLOSED",
}
TERMINAL_STATES = {"FILLED", "CANCELLED", "REJECTED", "CLOSED"}
ALLOWED_TRANSITIONS = {
    "CREATED": {"SUBMITTING", "REJECTED"},
    "SUBMITTING": {"ACKNOWLEDGED", "REJECTED", "UNKNOWN"},
    "ACKNOWLEDGED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "UNKNOWN"},
    "PARTIALLY_FILLED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "UNKNOWN", "CLOSED"},
    "CANCEL_PENDING": {"ACKNOWLEDGED", "CANCELLED", "PARTIALLY_FILLED", "FILLED", "UNKNOWN"},
    "UNKNOWN": {"ACKNOWLEDGED", "PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED"},
    "FILLED": set(), "CANCELLED": set(), "REJECTED": set(), "CLOSED": set(),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ExecutionLedger:
    """SQLite WAL ledger for idempotent intents and append-only state events."""

    def __init__(self, path: str | os.PathLike):
        self.path = str(Path(path).expanduser().resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self):
        con = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            con.execute("PRAGMA foreign_keys=ON")
            yield con
        finally:
            con.close()

    def _initialize(self):
        with self._connection() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS execution_control (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS order_intents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    mode TEXT NOT NULL CHECK(mode IN ('PAPER','LIVE')),
                    instrument TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    order_type TEXT NOT NULL,
                    limit_price REAL,
                    state TEXT NOT NULL,
                    broker_order_id TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_error TEXT
                );
                CREATE TABLE IF NOT EXISTS order_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    intent_id INTEGER NOT NULL REFERENCES order_intents(id),
                    from_state TEXT,
                    to_state TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS broker_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_type TEXT NOT NULL,
                    source_timestamp TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    verified INTEGER NOT NULL CHECK(verified IN (0,1)),
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_order_state ON order_intents(state);
                CREATE INDEX IF NOT EXISTS idx_order_events_intent ON order_events(intent_id,id);
            """)
            con.execute(
                "INSERT OR IGNORE INTO execution_control(key,value,updated_at) VALUES('kill_switch','ON',?)",
                (_utc_now(),),
            )

    def kill_switch_active(self) -> bool:
        with self._connection() as con:
            row = con.execute(
                "SELECT value FROM execution_control WHERE key='kill_switch'"
            ).fetchone()
            return not row or row["value"] != "OFF"

    @contextmanager
    def buy_submission_guard(self):
        """Serialize the final BUY gate and broker POST against kill-switch updates.

        The SQLite write lock is intentionally held through the network call.
        A concurrent kill-switch activation waits, so it cannot report itself
        active while a later BUY POST is still being admitted.
        """
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT value FROM execution_control WHERE key='kill_switch'"
            ).fetchone()
            allowed = bool(row and row["value"] == "OFF")
            try:
                yield allowed
            finally:
                con.rollback()

    def set_kill_switch(self, active: bool, *, reason: str):
        if not isinstance(active, bool) or not str(reason).strip():
            raise ValueError("A boolean state and non-empty reason are required.")
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                """INSERT INTO execution_control(key,value,updated_at) VALUES('kill_switch',?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                ("ON" if active else "OFF", _utc_now()),
            )
            con.execute(
                """INSERT INTO order_events(intent_id,from_state,to_state,event_type,detail_json,created_at)
                   SELECT id,state,state,'KILL_SWITCH',?,? FROM order_intents WHERE state NOT IN ('FILLED','CANCELLED','REJECTED','CLOSED')""",
                (_json({"active": active, "reason": reason}), _utc_now()),
            )
            con.commit()

    def create_intent(self, *, idempotency_key: str, mode: str, instrument: str,
                      side: str, quantity: int, order_type: str,
                      limit_price: Optional[float] = None,
                      allow_live: bool = False,
                      allow_exit_from_partial_fill: bool = False) -> dict:
        values = [idempotency_key, instrument, order_type]
        if any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError("Idempotency key, instrument and order type are required.")
        mode, side = str(mode).upper(), str(side).upper()
        if mode not in {"PAPER", "LIVE"} or side not in {"BUY", "SELL"}:
            raise ValueError("Order mode or side is invalid.")
        if mode == "LIVE" and allow_live is not True:
            raise ValueError("Live order intent requires the explicit live-execution gate.")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("Quantity must be a positive integer.")
        if limit_price is not None and (isinstance(limit_price, bool) or not isinstance(limit_price, (int, float)) or limit_price <= 0):
            raise ValueError("Limit price must be positive when supplied.")
        now = _utc_now()
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            existing = con.execute(
                "SELECT * FROM order_intents WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing:
                requested = {
                    "mode": mode,
                    "instrument": instrument.strip(),
                    "side": side,
                    "quantity": quantity,
                    "order_type": order_type.strip().upper(),
                    "limit_price": None if limit_price is None else float(limit_price),
                }
                stored = {
                    "mode": existing["mode"],
                    "instrument": existing["instrument"],
                    "side": existing["side"],
                    "quantity": existing["quantity"],
                    "order_type": existing["order_type"],
                    "limit_price": existing["limit_price"],
                }
                if requested != stored:
                    raise ValueError(
                        "Idempotency key was already used with different order parameters."
                    )
                return dict(existing)
            switch = con.execute(
                "SELECT value FROM execution_control WHERE key='kill_switch'"
            ).fetchone()
            if side == "BUY" and (not switch or switch["value"] != "OFF"):
                raise RuntimeError("Persistent kill switch is ON; new BUY intent creation is blocked.")
            unresolved = con.execute(
                "SELECT * FROM order_intents WHERE state IN ('CREATED','SUBMITTING','UNKNOWN','ACKNOWLEDGED','PARTIALLY_FILLED','CANCEL_PENDING') ORDER BY id"
            ).fetchall()
            if unresolved:
                partial_exit_sources = (
                    side == "SELL"
                    and allow_exit_from_partial_fill is True
                    and all(
                        row["state"] == "PARTIALLY_FILLED"
                        and row["side"] == "BUY"
                        and row["instrument"].strip().upper() == instrument.strip().upper()
                        for row in unresolved
                    )
                )
                if not partial_exit_sources:
                    raise RuntimeError("An unresolved or open order exists; reconcile it before creating another intent.")
            cur = con.execute(
                """INSERT INTO order_intents
                   (idempotency_key,mode,instrument,side,quantity,order_type,limit_price,state,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,'CREATED',?,?)""",
                (idempotency_key, mode, instrument.strip(), side, quantity,
                 order_type.strip().upper(), limit_price, now, now),
            )
            intent_id = cur.lastrowid
            con.execute(
                """INSERT INTO order_events(intent_id,from_state,to_state,event_type,detail_json,created_at)
                   VALUES(?,NULL,'CREATED','INTENT_CREATED',?,?)""",
                (intent_id, _json({"mode": mode, "instrument": instrument, "side": side,
                                   "quantity": quantity, "order_type": order_type,
                                   "limit_price": limit_price}), now),
            )
            con.commit()
            row = con.execute("SELECT * FROM order_intents WHERE id=?", (intent_id,)).fetchone()
            return dict(row)

    def transition(self, intent_id: int, new_state: str, *, event_type: str,
                   detail: Optional[dict] = None, broker_order_id: Optional[str] = None,
                   last_error: Optional[str] = None):
        new_state = str(new_state).upper()
        if new_state not in ORDER_STATES or not str(event_type).strip():
            raise ValueError("Invalid order state or event type.")
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM order_intents WHERE id=?", (intent_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown intent id: {intent_id}")
            old = row["state"]
            if new_state not in ALLOWED_TRANSITIONS[old]:
                raise ValueError(f"Illegal order transition: {old} -> {new_state}")
            if broker_order_id is not None and not str(broker_order_id).strip():
                raise ValueError("Broker order id cannot be blank.")
            if (broker_order_id is not None and row["broker_order_id"] is not None
                    and str(broker_order_id) != row["broker_order_id"]):
                raise ValueError("Broker order id is immutable once assigned to an intent.")
            now = _utc_now()
            con.execute(
                """UPDATE order_intents SET state=?,broker_order_id=COALESCE(?,broker_order_id),
                   updated_at=?,last_error=? WHERE id=?""",
                (new_state, broker_order_id, now, last_error, intent_id),
            )
            con.execute(
                """INSERT INTO order_events(intent_id,from_state,to_state,event_type,detail_json,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (intent_id, old, new_state, event_type, _json(detail or {}), now),
            )
            con.commit()

    def record_broker_observation(self, *, snapshot_type: str, source_timestamp: str,
                                  payload, verified: bool):
        if not snapshot_type.strip() or not source_timestamp.strip():
            raise ValueError("Snapshot type and source timestamp are required.")
        if not isinstance(verified, bool):
            raise ValueError("verified must be a boolean.")
        # Reject malformed timestamps; timezone is mandatory to avoid ambiguous ordering.
        stamp = datetime.fromisoformat(source_timestamp.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Broker snapshot timestamp must include a timezone.")
        with self._connection() as con:
            con.execute(
                """INSERT INTO broker_observations
                   (snapshot_type,source_timestamp,observed_at,verified,payload_json)
                   VALUES(?,?,?,?,?)""",
                (snapshot_type.strip().lower(), stamp.isoformat(), _utc_now(),
                 int(verified), _json(payload)),
            )

    def unresolved_orders(self) -> list[dict]:
        with self._connection() as con:
            rows = con.execute(
                "SELECT * FROM order_intents WHERE state IN ('CREATED','SUBMITTING','UNKNOWN','ACKNOWLEDGED','PARTIALLY_FILLED','CANCEL_PENDING') ORDER BY id"
            ).fetchall()
            return [dict(row) for row in rows]

    def events(self, intent_id: int) -> list[dict]:
        with self._connection() as con:
            rows = con.execute(
                "SELECT * FROM order_events WHERE intent_id=? ORDER BY id", (intent_id,)
            ).fetchall()
            return [dict(row) for row in rows]

    def latest_verified_observation(self, snapshot_type: str):
        with self._connection() as con:
            row = con.execute(
                """SELECT * FROM broker_observations WHERE snapshot_type=? AND verified=1
                   ORDER BY id DESC LIMIT 1""", (snapshot_type.strip().lower(),)
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["payload"] = json.loads(result.pop("payload_json"))
            return result


class ExclusiveWorkerLock:
    """Crash-released OS file lock. It prevents two local workers sharing one lock path."""

    def __init__(self, path: str | os.PathLike):
        self.path = str(Path(path).expanduser().resolve())
        self._file = None

    def acquire(self) -> bool:
        if self._file is not None:
            return True
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError):
            handle.close()
            return False
        self._file = handle
        return True

    def release(self):
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("Another execution worker already holds the exclusive lock.")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


def new_idempotency_key() -> str:
    """Generate a random identifier for an explicitly-created local intent."""
    return uuid.uuid4().hex
