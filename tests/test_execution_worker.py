from datetime import datetime, timedelta, timezone

import pytest

from backend.execution_runtime import create_angel_one_execution_worker
from backend.execution_safety import ExecutionLedger
from backend.execution_worker import ExecutionWorkerSupervisor, WorkerState


def clean_recovery():
    return {
        "reconciled": [],
        "manual_review": [],
        "snapshot_timestamp": datetime.now(timezone.utc).isoformat(),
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



def test_worker_rejects_stale_reconciliation_snapshot(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    stale = {
        **clean_recovery(),
        "snapshot_timestamp": (datetime.now(timezone.utc) - timedelta(seconds=31)).isoformat(),
    }
    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=lambda: stale)
    result = worker.start()
    assert result["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert result["lock_held"] is False


@pytest.mark.parametrize("field,value", [
    ("open_nfo_positions", True),
    ("pending_nfo_orders", "0"),
    ("open_nfo_positions", -1),
])
def test_worker_rejects_non_integer_or_invalid_position_counts(tmp_path, field, value):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    result = {**clean_recovery(), field: value}
    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=lambda: result)
    status = worker.start()
    assert status["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert status["lock_held"] is False


def test_refresh_while_stopped_does_not_acquire_worker_lock(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    calls = []
    worker = ExecutionWorkerSupervisor(
        ledger=ledger, reconcile=lambda: calls.append("called") or clean_recovery()
    )
    status = worker.refresh()
    assert status["state"] == WorkerState.STOPPED.value
    assert status["lock_held"] is False
    assert calls == []


def test_angel_one_runtime_factory_uses_only_read_only_reconciliation(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    account_api = object()
    calls = []

    class FakeCoordinator:
        def __init__(self):
            self.account_api = account_api

        def reconcile_broker_state(self, *, account_api):
            calls.append(account_api)
            return clean_recovery()

    worker = create_angel_one_execution_worker(
        ledger=ledger, coordinator=FakeCoordinator()
    )
    status = worker.start()
    assert calls == [account_api]
    assert status["state"] == WorkerState.READY_IDLE.value
    assert status["can_submit_orders"] is False
    worker.stop()


def test_angel_one_runtime_factory_requires_read_only_account_api(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")

    class MissingAccountAPI:
        account_api = None

        def reconcile_broker_state(self, *, account_api):
            raise AssertionError("must not be called")

    with pytest.raises(ValueError, match="account API"):
        create_angel_one_execution_worker(
            ledger=ledger, coordinator=MissingAccountAPI()
        )



def test_refresh_reconciles_broker_state_again_before_remaining_ready(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    calls = []

    def reconcile():
        calls.append("snapshot")
        return clean_recovery()

    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=reconcile)
    assert worker.start()["state"] == WorkerState.READY_IDLE.value
    refreshed = worker.refresh()
    assert calls == ["snapshot", "snapshot"]
    assert refreshed["state"] == WorkerState.READY_IDLE.value
    assert refreshed["lock_held"] is True
    worker.stop()


def test_refresh_blocks_and_releases_lock_when_broker_snapshot_becomes_stale(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    calls = []

    def reconcile():
        calls.append("snapshot")
        if len(calls) == 1:
            return clean_recovery()
        return {
            **clean_recovery(),
            "snapshot_timestamp": (
                datetime.now(timezone.utc) - timedelta(seconds=31)
            ).isoformat(),
        }

    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=reconcile)
    assert worker.start()["state"] == WorkerState.READY_IDLE.value
    blocked = worker.refresh()
    assert blocked["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert blocked["lock_held"] is False
    assert blocked["can_submit_orders"] is False


def test_refresh_blocks_when_manual_review_appears(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="isolated test")
    calls = []

    def reconcile():
        calls.append("snapshot")
        if len(calls) == 1:
            return clean_recovery()
        return {**clean_recovery(), "manual_review": [{"reason": "unknown broker order"}]}

    worker = ExecutionWorkerSupervisor(ledger=ledger, reconcile=reconcile)
    assert worker.start()["state"] == WorkerState.READY_IDLE.value
    blocked = worker.refresh()
    assert blocked["state"] == WorkerState.BLOCKED_RECONCILIATION.value
    assert blocked["lock_held"] is False
