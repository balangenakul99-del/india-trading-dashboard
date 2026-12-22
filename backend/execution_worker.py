"""Fail-closed local execution-worker lifecycle guard.

This module owns worker exclusivity and startup recovery only. It does not
contain a strategy loop and cannot submit, modify, or cancel broker orders.
"""
from __future__ import annotations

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
    """Own one local worker lock and require clean broker recovery before idle-ready.

    `reconcile` must be a read-only callback that refreshes broker order, trade,
    position and RMS snapshots and returns the coordinator's reconciliation result.
    The supervisor never changes the persistent kill switch and never places orders.
    """

    def __init__(
        self,
        *,
        ledger: ExecutionLedger,
        reconcile: Callable[[], dict],
        lock_path: str | Path | None = None,
    ):
        if not callable(reconcile):
            raise TypeError("A read-only broker reconciliation callback is required.")
        self.ledger = ledger
        self.reconcile = reconcile
        path = Path(lock_path) if lock_path is not None else Path(ledger.path).with_name("execution-worker.lock")
        self.lock = ExclusiveWorkerLock(path)
        self.state = WorkerState.STOPPED
        self.last_recovery: dict | None = None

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
            if not isinstance(result, dict):
                raise ValueError("Reconciliation returned an invalid result.")
            self.last_recovery = result
            reconciled = result.get("reconciled")
            manual_review = result.get("manual_review")
            snapshot_timestamp = result.get("snapshot_timestamp")
            try:
                from datetime import datetime
                stamp = datetime.fromisoformat(str(snapshot_timestamp))
                timestamp_valid = stamp.tzinfo is not None
            except (TypeError, ValueError):
                timestamp_valid = False
            try:
                open_positions = int(result.get("open_nfo_positions"))
                pending_orders = int(result.get("pending_nfo_orders"))
                counts_valid = open_positions >= 0 and pending_orders >= 0
            except (TypeError, ValueError, OverflowError):
                counts_valid = False
            if (
                not isinstance(reconciled, list)
                or not isinstance(manual_review, list)
                or manual_review
                or not timestamp_valid
                or not counts_valid
                or open_positions != 0
                or pending_orders != 0
            ):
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
        if not self.lock.acquire():
            self.state = WorkerState.LOCK_UNAVAILABLE
            return self.status()
        if self.state not in {WorkerState.READY_IDLE, WorkerState.PAUSED_KILL_SWITCH}:
            self.state = WorkerState.BLOCKED_RECONCILIATION
        elif self.ledger.kill_switch_active():
            self.state = WorkerState.PAUSED_KILL_SWITCH
        elif self.ledger.unresolved_orders():
            self.state = WorkerState.BLOCKED_RECONCILIATION
        else:
            self.state = WorkerState.READY_IDLE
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
