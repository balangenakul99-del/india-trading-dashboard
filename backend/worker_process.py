"""Supervised process loop for the read-only execution worker.

A host process must construct the authenticated worker and call
run_worker_process(). This module never loads credentials or creates broker
clients, and it has no order-submission capability.
"""
from __future__ import annotations

from threading import Event
from time import monotonic
from typing import Callable

from backend.execution_worker import ExecutionWorkerSupervisor


def run_worker_process(
    worker: ExecutionWorkerSupervisor,
    *,
    poll_interval_seconds: float = 5.0,
    stop_event: Event | None = None,
    on_status: Callable[[dict], None] | None = None,
) -> int:
    """Run repeated read-only reconciliation until stopped or blocked.

    Returns 0 after an orderly stop, 2 if startup/reconciliation is blocked.
    The caller owns process creation and credential/session construction.
    """
    if not isinstance(worker, ExecutionWorkerSupervisor):
        raise TypeError("A configured ExecutionWorkerSupervisor is required.")
    if (
        isinstance(poll_interval_seconds, bool)
        or not isinstance(poll_interval_seconds, (int, float))
        or poll_interval_seconds < 1
        or poll_interval_seconds > 60
    ):
        raise ValueError("Worker poll interval must be between 1 and 60 seconds.")

    stop = stop_event or Event()
    status = worker.start()
    if on_status is not None:
        on_status(status)
    if status["state"] not in {"READY_IDLE", "PAUSED_KILL_SWITCH"}:
        worker.stop()
        return 2

    try:
        while not stop.wait(float(poll_interval_seconds)):
            status = worker.refresh()
            if on_status is not None:
                on_status(status)
            if status["state"] not in {"READY_IDLE", "PAUSED_KILL_SWITCH"}:
                return 2
    finally:
        worker.stop()
    return 0
