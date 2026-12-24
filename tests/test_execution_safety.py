from datetime import datetime, timezone
import pytest

from backend.execution_safety import ExecutionLedger, ExclusiveWorkerLock


def test_kill_switch_defaults_on_and_persists(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = ExecutionLedger(path)
    assert ledger.kill_switch_active()
    with pytest.raises(RuntimeError):
        ledger.create_intent(idempotency_key="a", mode="PAPER", instrument="NIFTY",
                             side="BUY", quantity=1, order_type="LIMIT", limit_price=10)
    ledger.set_kill_switch(False, reason="test setup")
    assert not ExecutionLedger(path).kill_switch_active()
    ledger.set_kill_switch(True, reason="emergency")
    assert ExecutionLedger(path).kill_switch_active()


def test_intent_is_idempotent_and_audited(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="paper test")
    first = ledger.create_intent(idempotency_key="same-key", mode="PAPER",
                                 instrument="NIFTY", side="BUY", quantity=1,
                                 order_type="LIMIT", limit_price=100.0)
    again = ledger.create_intent(idempotency_key="same-key", mode="PAPER",
                                 instrument="NIFTY", side="BUY", quantity=1,
                                 order_type="LIMIT", limit_price=100.0)
    assert first["id"] == again["id"]
    assert len(ledger.events(first["id"])) == 1


def test_idempotency_key_reuse_with_different_parameters_is_rejected(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="paper test")
    ledger.create_intent(idempotency_key="same-key", mode="PAPER",
                         instrument="NIFTY", side="BUY", quantity=1,
                         order_type="LIMIT", limit_price=100.0)
    with pytest.raises(ValueError, match="different order parameters"):
        ledger.create_intent(idempotency_key="same-key", mode="PAPER",
                             instrument="BANKNIFTY", side="BUY", quantity=1,
                             order_type="LIMIT", limit_price=100.0)


def test_uncertain_submit_blocks_second_intent_and_survives_restart(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = ExecutionLedger(path)
    ledger.set_kill_switch(False, reason="test")
    intent = ledger.create_intent(idempotency_key="one", mode="PAPER",
                                  instrument="NIFTY", side="BUY", quantity=1,
                                  order_type="LIMIT", limit_price=100.0)
    ledger.transition(intent["id"], "SUBMITTING", event_type="SUBMIT_STARTED")
    ledger.transition(intent["id"], "UNKNOWN", event_type="SUBMIT_RESULT_UNCERTAIN",
                      last_error="timeout")
    restarted = ExecutionLedger(path)
    assert restarted.unresolved_orders()[0]["state"] == "UNKNOWN"
    with pytest.raises(RuntimeError, match="unresolved"):
        restarted.create_intent(idempotency_key="two", mode="PAPER",
                                 instrument="NIFTY", side="BUY", quantity=1,
                                 order_type="LIMIT", limit_price=101.0)


def test_illegal_transition_and_duplicate_broker_order_id_rejected(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test")
    one = ledger.create_intent(idempotency_key="one", mode="PAPER",
                               instrument="NIFTY", side="BUY", quantity=1,
                               order_type="LIMIT", limit_price=100.0)
    with pytest.raises(ValueError, match="Illegal"):
        ledger.transition(one["id"], "FILLED", event_type="bad")
    ledger.transition(one["id"], "SUBMITTING", event_type="start")
    ledger.transition(one["id"], "ACKNOWLEDGED", event_type="ack", broker_order_id="B-1")
    ledger.transition(one["id"], "FILLED", event_type="fill")
    two = ledger.create_intent(idempotency_key="two", mode="PAPER",
                               instrument="NIFTY", side="BUY", quantity=1,
                               order_type="LIMIT", limit_price=100.0)
    ledger.transition(two["id"], "SUBMITTING", event_type="start")
    with pytest.raises(Exception):
        ledger.transition(two["id"], "ACKNOWLEDGED", event_type="ack", broker_order_id="B-1")


def test_broker_order_id_cannot_be_changed_after_assignment(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test")
    intent = ledger.create_intent(idempotency_key="stable-id", mode="PAPER",
                                  instrument="NIFTY", side="BUY", quantity=1,
                                  order_type="LIMIT", limit_price=100.0)
    ledger.transition(intent["id"], "SUBMITTING", event_type="start")
    ledger.transition(intent["id"], "ACKNOWLEDGED", event_type="ack",
                      broker_order_id="BROKER-1")
    with pytest.raises(ValueError, match="immutable"):
        ledger.transition(intent["id"], "PARTIALLY_FILLED", event_type="fill",
                          broker_order_id="BROKER-2")


def test_only_verified_timezone_aware_broker_observations_are_returned(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.record_broker_observation(snapshot_type="positions",
        source_timestamp="2026-12-15T09:30:00+05:30",
        payload={"netqty": "0"}, verified=False)
    assert ledger.latest_verified_observation("positions") is None
    ledger.record_broker_observation(snapshot_type="positions",
        source_timestamp="2026-12-15T09:31:00+05:30",
        payload={"netqty": "0"}, verified=True)
    assert ledger.latest_verified_observation("positions")["payload"] == {"netqty": "0"}


def test_worker_lock_is_exclusive_and_released(tmp_path):
    lock_path = tmp_path / "worker.lock"
    first = ExclusiveWorkerLock(lock_path)
    second = ExclusiveWorkerLock(lock_path)
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_intent_validation_rejects_bad_inputs(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test")
    with pytest.raises(ValueError):
        ledger.create_intent(idempotency_key="x", mode="LIVE", instrument="NIFTY",
                             side="BUY", quantity=0, order_type="MARKET")
    with pytest.raises(ValueError):
        ledger.record_broker_observation(snapshot_type="orders",
            source_timestamp="2026-12-15T09:30:00", payload=[], verified=True)


def test_live_intent_requires_explicit_gate_and_persistent_kill_switch(tmp_path):
    ledger = ExecutionLedger(tmp_path / "live-ledger.sqlite3")
    with pytest.raises(ValueError, match="explicit live-execution gate"):
        ledger.create_intent(
            idempotency_key="live-1", mode="LIVE", instrument="NIFTY26DEC24000CE",
            side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0,
        )
    with pytest.raises(RuntimeError, match="kill switch"):
        ledger.create_intent(
            idempotency_key="live-2", mode="LIVE", instrument="NIFTY26DEC24000CE",
            side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0,
            allow_live=True,
        )
    ledger.set_kill_switch(False, reason="unit test only")
    intent = ledger.create_intent(
        idempotency_key="live-3", mode="LIVE", instrument="NIFTY26DEC24000CE",
        side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0,
        allow_live=True,
    )
    assert intent["mode"] == "LIVE"
    assert intent["state"] == "CREATED"



def test_live_sell_intent_is_allowed_under_entry_kill_switch(tmp_path):
    ledger = ExecutionLedger(tmp_path / "live-ledger.sqlite3")
    with pytest.raises(RuntimeError, match="new BUY"):
        ledger.create_intent(
            idempotency_key="blocked-buy", mode="LIVE", instrument="NIFTY26DEC24000CE",
            side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0,
            allow_live=True,
        )
    intent = ledger.create_intent(
        idempotency_key="risk-reducing-sell", mode="LIVE",
        instrument="NIFTY26DEC24000CE", side="SELL", quantity=65,
        order_type="STOPLOSS_LIMIT", limit_price=9.40, allow_live=True,
    )
    assert intent["side"] == "SELL"
    assert ledger.kill_switch_active()

def test_created_intent_reserves_single_order_slot_atomically(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test")
    ledger.create_intent(
        idempotency_key="first-created", mode="LIVE", instrument="NIFTY26DEC24000CE",
        side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    with pytest.raises(RuntimeError, match="unresolved or open order"):
        ledger.create_intent(
            idempotency_key="second-created", mode="LIVE", instrument="NIFTY26DEC24000PE",
            side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0, allow_live=True,
        )


def test_only_matching_partial_buy_can_admit_one_risk_reducing_sell(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test setup")
    partial = ledger.create_intent(
        idempotency_key="partial-buy", mode="LIVE", instrument="NIFTY26DEC24000CE",
        side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(partial["id"], "SUBMITTING", event_type="submit")
    ledger.transition(partial["id"], "UNKNOWN", event_type="uncertain")
    ledger.transition(partial["id"], "PARTIALLY_FILLED", event_type="reconciled-partial")
    exit_intent = ledger.create_intent(
        idempotency_key="partial-exit", mode="LIVE", instrument="NIFTY26DEC24000CE",
        side="SELL", quantity=65, order_type="LIMIT", limit_price=9.5,
        allow_live=True, allow_exit_from_partial_fill=True,
    )
    assert exit_intent["state"] == "CREATED"
    with pytest.raises(RuntimeError, match="unresolved or open order"):
        ledger.create_intent(
            idempotency_key="duplicate-exit", mode="LIVE", instrument="NIFTY26DEC24000CE",
            side="SELL", quantity=65, order_type="LIMIT", limit_price=9.4,
            allow_live=True, allow_exit_from_partial_fill=True,
        )

def test_closed_partial_fill_is_terminal(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test setup")
    intent = ledger.create_intent(
        idempotency_key="closed-partial", mode="LIVE", instrument="NIFTY26DEC24000CE",
        side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(intent["id"], "ACKNOWLEDGED", event_type="ack", broker_order_id="B-1")
    ledger.transition(intent["id"], "PARTIALLY_FILLED", event_type="partial")
    ledger.transition(intent["id"], "CLOSED", event_type="position-flat")
    with pytest.raises(ValueError, match="Illegal order transition"):
        ledger.transition(intent["id"], "ACKNOWLEDGED", event_type="invalid-reopen")

def test_created_intent_is_in_unresolved_recovery_set(tmp_path):
    ledger = ExecutionLedger(tmp_path / "ledger.sqlite3")
    ledger.set_kill_switch(False, reason="test setup")
    intent = ledger.create_intent(
        idempotency_key="created-recovery", mode="LIVE", instrument="NIFTY26DEC24000CE",
        side="BUY", quantity=65, order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    assert [row["id"] for row in ledger.unresolved_orders()] == [intent["id"]]
