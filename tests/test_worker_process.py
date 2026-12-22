from datetime import datetime, timezone

from backend.execution_safety import ExecutionLedger
from backend.execution_worker import ExecutionWorkerSupervisor, WorkerState
from backend.worker_process import run_worker_process


def clean_recovery():
    return {
        "reconciled": [],
        "manual_review": [],
        "snapshot_timestamp": datetime.now(timezone.utc).isoformat(),
        "open_nfo_positions": 0,
        "pending_nfo_orders": 0,
    }


class StopAfterOneRefresh:
    def __init__(self):
        self.calls = 0

    def wait(self, seconds):
        self.calls += 1
        assert seconds == 1
        return self.calls > 1


def test_process_loop_reconciles_until_graceful_stop_and_releases_lock(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    reconciliations = []
    statuses = []

    def reconcile():
        reconciliations.append("read")
        return clean_recovery()

    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=reconcile)
    code = run_worker_process(
        worker,
        poll_interval_seconds=1,
        stop_event=StopAfterOneRefresh(),
        on_status=statuses.append,
    )

    assert code == 0
    assert len(reconciliations) == 2
    assert statuses[0]["state"] == WorkerState.READY_IDLE.value
    assert statuses[1]["state"] == WorkerState.READY_IDLE.value
    assert statuses[-1]["can_submit_orders"] is False
    assert worker.status()["state"] == WorkerState.STOPPED.value
    assert worker.status()["lock_held"] is False


def test_process_loop_exits_nonzero_when_refresh_fails_closed(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    calls = []

    def reconcile():
        calls.append("read")
        if len(calls) == 1:
            return clean_recovery()
        raise TimeoutError("private broker detail must not be exposed")

    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=reconcile)
    statuses = []
    code = run_worker_process(
        worker,
        poll_interval_seconds=1,
        stop_event=StopAfterOneRefresh(),
        on_status=statuses.append,
    )

    assert code == 2
    assert statuses[-1]["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert statuses[-1]["last_recovery"] == {"error": "TimeoutError"}
    assert worker.status()["state"] == WorkerState.STOPPED.value
    assert worker.status()["lock_held"] is False


def test_process_loop_rejects_invalid_poll_interval(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=clean_recovery)
    try:
        run_worker_process(worker, poll_interval_seconds=0)
    except ValueError as exc:
        assert "between 1 and 60" in str(exc)
    else:
        raise AssertionError("invalid poll interval should be rejected")
