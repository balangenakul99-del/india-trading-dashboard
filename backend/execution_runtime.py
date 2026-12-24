"""Wire the local worker guard to the coordinator's read-only account reconciliation.

This module deliberately exposes no order-submission methods and never starts
or enables live execution as a side effect.
"""
from __future__ import annotations

from pathlib import Path

from backend.execution_safety import ExecutionLedger
from backend.execution_worker import ExecutionWorkerSupervisor


def create_angel_one_execution_worker(
    *,
    ledger: ExecutionLedger,
    coordinator,
    lock_path: str | Path | None = None,
    max_recovery_age_seconds: float = 30.0,
) -> ExecutionWorkerSupervisor:
    """Build a worker whose only broker callback is read-only reconciliation.

    The coordinator must have an AngelOneAccountAPI instance. The callback
    captures that API and invokes reconcile_broker_state only; order_api is
    never accepted, inspected, or called by this factory.
    """
    account_api = getattr(coordinator, "account_api", None)
    reconcile_method = getattr(coordinator, "reconcile_broker_state", None)
    if account_api is None or not callable(reconcile_method):
        raise ValueError(
            "An Angel One account API and read-only reconciliation method are required."
        )

    def reconcile_read_only() -> dict:
        return reconcile_method(account_api=account_api)

    return ExecutionWorkerSupervisor(
        ledger=ledger,
        reconcile=reconcile_read_only,
        lock_path=lock_path,
        max_recovery_age_seconds=max_recovery_age_seconds,
    )
