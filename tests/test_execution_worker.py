from backend.execution_safety import ExecutionLedger
from backend.execution_worker import ExecutionWorkerSupervisor, WorkerState


def clean_recovery():
    return {
        "reconciled": [],
        "manual_review": [],
        "snapshot_timestamp": "2026-12-22T10:00:00+05:30",
        "open_nfo_positions": 0,
        "pending_nfo_orders": 0,
    }


def test_worker_starts_paused_by_default_and_never_clears_kill_switch(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=clean_recovery)
    result = worker.start()
    assert result["state"] == WorkerState.PAUSED_KILL_SWITCH.value
    assert result["lock_held"] is True
    assert result["can_submit_orders"] is False
    assert ledger.kill_switch_active()
    worker.stop()
    assert ledger.kill_switch_active()


def test_worker_requires_reconciliation_before_idle_ready(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    calls = []
    worker = ExecutionWorkerSupervisor(
        ledger=ledger, reconcile=lambda: calls.append("reconciled") or clean_recovery()
    )
    result = worker.start()
    assert calls == ["reconciled"]
    assert result["state"] == WorkerState.READY_IDLE.value
    assert result["can_submit_orders"] is False
    worker.stop()


def test_worker_refuses_second_process_lock(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    lock_path = tmp_path / "worker.lock"
    first = ExecutionWorkerSupervisor(
        ledger=ledger, reconcile=clean_recovery, lock_path=lock_path
    )
    second = ExecutionWorkerSupervisor(
        ledger=ledger, reconcile=clean_recovery, lock_path=lock_path
    )
    assert first.start()["state"] == WorkerState.READY_IDLE.value
    result = second.start()
    assert result["state"] == WorkerState.LOCK_UNAVAILABLE.value
    assert result["lock_held"] is False
    first.stop()
    assert second.start()["state"] == WorkerState.READY_IDLE.value
    second.stop()


def test_manual_review_blocks_start_and_releases_lock(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    worker = ExecutionWorkerSupervisor(
        ledger=ledger,
        reconcile=lambda: {"reconciled": [], "manual_review": [{"reason": "unknown order"}]},
    )
    result = worker.start()
    assert result["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert result["lock_held"] is False


def test_reconciliation_exception_fails_closed(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")

    def fail():
        raise TimeoutError("do not persist exception details")

    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=fail)
    result = worker.start()
    assert result["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert result["last_recovery"] == {"error": "TimeoutError"}
    assert result["lock_held"] is False


def test_kill_switch_activation_pauses_running_worker(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=clean_recovery)
    assert worker.start()["state"] == WorkerState.READY_IDLE.value
    ledger.set_kill_switch(True, reason="emergency test")
    result = worker.refresh()
    assert result["state"] == WorkerState.PAUSED_KILL_SWITCH.value
    assert result["lock_held"] is True
    worker.stop()


def test_unresolved_intent_blocks_worker_even_after_reconcile(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    ledger.create_intent(
        idempotency_key="uncertain", mode="PAPER", instrument="NIFTY",
        side="BUY", quantity=1, order_type="LIMIT", limit_price=100,
    )
    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=clean_recovery)
    result = worker.start()
    assert result["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert result["unresolved_intents"] == 1
    assert result["lock_held"] is False



def test_worker_blocks_malformed_or_incomplete_reconciliation(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    for result in (
        {"manual_review": []},
        {**clean_recovery(), "snapshot_timestamp": "not-a-timestamp"},
        {**clean_recovery(), "pending_nfo_orders": 1},
        {**clean_recovery(), "open_nfo_positions": 1},
    ):
        worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=lambda r=result: r)
        status = worker.start()
        assert status["state"] == WorkerState.BLOCKED_RECONCILIATION.value
        assert status["lock_held"] is False
