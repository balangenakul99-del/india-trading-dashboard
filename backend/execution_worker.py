"""Fail-closed local execution-worker lifecycle guard.

This module owns worker exclusivity and startup recovery only. It does not
contain a strategy loop and cannot submit, modify, or cancel broker orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable

from backend.execution_safety import ExecutionLedger, ExclusiveWorkerLock


class WorkerState(str, Enum):
    STOPPED = "STOPPED"
    RECOVERING = "RECOVERING"
    READY_IDLE = "READY_IDLE"
    PAUSED_KILL_SWITCH = "PAUSED_KILL_SWITCH"
    BLOCKED_RECONCILIATION = "BLOCKED_RECONCILIATION"
    LOCK_UNAVAILABLE = "LOCK_UNAVAILABLE"


class ExecutionWorkerSupervisor:
    """Own one local worker lock and require fresh, clean broker recovery.

    The reconciliation callback must be read-only and return a fresh snapshot
    timestamp, zero open NFO positions, zero pending NFO orders, and no manual
    review items. This supervisor never changes the kill switch or places orders.
    """

    def __init__(
        self,
        *,
        ledger: ExecutionLedger,
        reconcile: Callable[[], dict],
        lock_path: str | Path | None = None,
        max_recovery_age_seconds: float = 30.0,
    ):
        if not callable(reconcile):
            raise TypeError("A read-only broker reconciliation callback is required.")
        if (
            isinstance(max_recovery_age_seconds, bool)
            or not isinstance(max_recovery_age_seconds, (int, float))
            or max_recovery_age_seconds <= 0
        ):
            raise ValueError("Recovery freshness limit must be positive.")
        self.ledger = ledger
        self.reconcile = reconcile
        self.max_recovery_age_seconds = float(max_recovery_age_seconds)
        path = Path(lock_path) if lock_path is not None else Path(ledger.path).with_name("execution-worker.lock")
        self.lock = ExclusiveWorkerLock(path)
        self.state = WorkerState.STOPPED
        self.last_recovery: dict | None = None

    def _recovery_is_safe(self, result: object) -> bool:
        if not isinstance(result, dict):
            return False
        reconciled = result.get("reconciled")
        manual_review = result.get("manual_review")
        if not isinstance(reconciled, list) or not isinstance(manual_review, list) or manual_review:
            return False

        try:
            stamp = datetime.fromisoformat(str(result.get("snapshot_timestamp")))
            if stamp.tzinfo is None:
                return False
            age = (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
            if age < -2 or age > self.max_recovery_age_seconds:
                return False
        except (TypeError, ValueError, OverflowError):
            return False

        counts = (result.get("open_nfo_positions"), result.get("pending_nfo_orders"))
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts):
            return False
        return counts == (0, 0)

    def start(self) -> dict:
        """Acquire exclusivity, reconcile first, and never clear the kill switch."""
        if self.state in {WorkerState.READY_IDLE, WorkerState.PAUSED_KILL_SWITCH}:
            return self.status()
        if not self.lock.acquire():
            self.state = WorkerState.LOCK_UNAVAILABLE
            return self.status()

        self.state = WorkerState.RECOVERING
        try:
            result = self.reconcile()
            self.last_recovery = result if isinstance(result, dict) else {"error": "InvalidReconciliation"}
            if not self._recovery_is_safe(result):
                self.state = WorkerState.BLOCKED_RECONCILIATION
                self.lock.release()
                return self.status()
            if self.ledger.unresolved_orders():
                self.state = WorkerState.BLOCKED_RECONCILIATION
                self.lock.release()
                return self.status()
            self.state = (
                WorkerState.PAUSED_KILL_SWITCH
                if self.ledger.kill_switch_active()
                else WorkerState.READY_IDLE
            )
            return self.status()
        except Exception as exc:
            self.last_recovery = {"error": type(exc).__name__}
            self.state = WorkerState.BLOCKED_RECONCILIATION
            self.lock.release()
            return self.status()

    def refresh(self) -> dict:
        """Re-check persistent controls; this method performs no trading action."""
        if self.state not in {WorkerState.READY_IDLE, WorkerState.PAUSED_KILL_SWITCH}:
            return self.status()
        if not self.lock.acquire():
            self.state = WorkerState.LOCK_UNAVAILABLE
            return self.status()
        self.state = WorkerState.RECOVERING
        try:
            result = self.reconcile()
            self.last_recovery = result if isinstance(result, dict) else {"error": "InvalidReconciliation"}
            if not self._recovery_is_safe(result) or self.ledger.unresolved_orders():
                self.state = WorkerState.BLOCKED_RECONCILIATION
                self.lock.release()
                return self.status()
            self.state = (
                WorkerState.PAUSED_KILL_SWITCH
                if self.ledger.kill_switch_active()
                else WorkerState.READY_IDLE
            )
        except Exception as exc:
            self.last_recovery = {"error": type(exc).__name__}
            self.state = WorkerState.BLOCKED_RECONCILIATION
            self.lock.release()
        return self.status()

    def stop(self) -> dict:
        self.lock.release()
        self.state = WorkerState.STOPPED
        return self.status()

    def status(self) -> dict:
        return {
            "state": self.state.value,
            "lock_held": self.lock._file is not None,
            "kill_switch_active": self.ledger.kill_switch_active(),
            "unresolved_intents": len(self.ledger.unresolved_orders()),
            "last_recovery": self.last_recovery,
            "can_submit_orders": False,
        }
