from datetime import date, timedelta

import pytest

from backend.angel_order_api import LiveOrderBlocked, OrderSubmissionUncertain
from backend.execution_safety import ExecutionLedger
from backend.live_execution import LiveExecutionCoordinator


CONTRACT = {
    "symbol": "NIFTY2612424000CE",
    "token": "123456",
    "expiry": (date.today() + timedelta(days=5)).strftime("%d%b%Y").upper(),
    "lot_size": 65,
    "tick_size": 0.05,
}


class FakeOrderAPI:
    def __init__(self, result=None, error=None):
        self.result = result or {"order_id": "ANGEL-1", "status": "SUBMITTED"}
        self.error = error
        self.calls = 0

    def place_limit_order(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def make_coordinator(tmp_path, api):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="unit test")
    return LiveExecutionCoordinator(ledger=ledger, order_api=api), ledger


def test_confirmed_order_is_persisted_before_acknowledgement(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)

    result = coordinator.submit_confirmed_limit_buy(
        idempotency_key="live-order-1", contract=CONTRACT,
        price=10.00, budget=1500, user_confirmed=True,
    )

    assert result["order_id"] == "ANGEL-1"
    assert api.calls == 1
    row = ledger.unresolved_orders()[0]
    assert row["state"] == "ACKNOWLEDGED"
    assert row["broker_order_id"] == "ANGEL-1"
    assert [event["to_state"] for event in ledger.events(row["id"])] == [
        "CREATED", "SUBMITTING", "ACKNOWLEDGED"
    ]


def test_confirmation_is_required_before_intent_or_transport(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)

    with pytest.raises(LiveOrderBlocked, match="Explicit confirmation"):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key="live-order-2", contract=CONTRACT,
            price=10.00, budget=1500,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders() == []


def test_ambiguous_submission_is_persisted_unknown_and_not_retried(tmp_path):
    api = FakeOrderAPI(error=OrderSubmissionUncertain("timeout after POST"))
    coordinator, ledger = make_coordinator(tmp_path, api)
    args = dict(
        idempotency_key="live-order-3", contract=CONTRACT,
        price=10.00, budget=1500, user_confirmed=True,
    )

    with pytest.raises(OrderSubmissionUncertain):
        coordinator.submit_confirmed_limit_buy(**args)

    assert ledger.unresolved_orders()[0]["state"] == "UNKNOWN"
    with pytest.raises(LiveOrderBlocked, match="already UNKNOWN"):
        coordinator.submit_confirmed_limit_buy(**args)
    assert api.calls == 1


def test_local_gate_failure_is_recorded_rejected(tmp_path):
    api = FakeOrderAPI(error=LiveOrderBlocked("live routing disabled"))
    coordinator, ledger = make_coordinator(tmp_path, api)

    with pytest.raises(LiveOrderBlocked):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key="live-order-4", contract=CONTRACT,
            price=10.00, budget=1500, user_confirmed=True,
        )

    assert ledger.events(1)[-1]["to_state"] == "REJECTED"



def test_explicit_broker_rejection_is_terminal(tmp_path):
    from backend.angel_order_api import OrderRejected

    api = FakeOrderAPI(error=OrderRejected("insufficient funds"))
    coordinator, ledger = make_coordinator(tmp_path, api)

    with pytest.raises(OrderRejected):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key="live-order-5", contract=CONTRACT,
            price=10.00, budget=1500, user_confirmed=True,
        )

    assert ledger.events(1)[-1]["to_state"] == "REJECTED"
