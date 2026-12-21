from datetime import date, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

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
    "source": "ANGEL_ONE_MASTER",
    "master_loaded_at": datetime.now().astimezone().isoformat(),
    "master_verified_at": datetime.now().astimezone().isoformat(),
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

    def place_stoploss_limit_order(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result

    def cancel_order(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result

    def modify_limit_order(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def make_coordinator(tmp_path, api, account_api=None, session_verifier=None, entry_window_verifier=None):
    fresh_stamp = datetime.now().astimezone().isoformat()
    CONTRACT["master_loaded_at"] = fresh_stamp
    CONTRACT["master_verified_at"] = fresh_stamp
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="unit test")
    if account_api is None:
        account_api = FakeAccountAPI(orders=[], trades=[], rms={"availablecash": "5000"})
    return LiveExecutionCoordinator(
        ledger=ledger, order_api=api, account_api=account_api,
        session_verifier=session_verifier or (lambda _now: True),
        entry_window_verifier=entry_window_verifier or (lambda _now: True),
    ), ledger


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


def test_concurrent_buy_calls_cannot_both_reserve_or_submit(tmp_path):
    barrier = Barrier(2)

    class ConcurrentAccount(FakeAccountAPI):
        def get_order_book(self):
            barrier.wait(timeout=5)
            return super().get_order_book()

    api = FakeOrderAPI()
    account = ConcurrentAccount(orders=[], trades=[], rms={"availablecash": "5000"})
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)

    def submit(key):
        try:
            coordinator.submit_confirmed_limit_buy(
                idempotency_key=key, contract=dict(CONTRACT),
                price=10.00, budget=1500, user_confirmed=True,
            )
            return "submitted"
        except RuntimeError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(submit, ("concurrent-buy-a", "concurrent-buy-b")))

    assert outcomes.count("submitted") == 1
    assert api.calls == 1
    assert len(ledger.unresolved_orders()) == 1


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


class FakeAccountAPI:
    def __init__(self, orders, trades, positions=None, rms=None):
        self.orders = orders
        self.trades = trades
        self.positions = positions or []
        self.rms = rms or {"availablecash": "1500"}

    def get_order_book(self):
        return self.orders

    def get_trade_book(self):
        return self.trades

    def get_positions(self):
        return self.positions

    def get_rms(self):
        return self.rms


def create_acknowledged_intent(ledger, order_id="ANGEL-1"):
    intent = ledger.create_intent(
        idempotency_key="existing-order", mode="LIVE",
        instrument=CONTRACT["symbol"], side="BUY", quantity=65,
        order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(
        intent["id"], "ACKNOWLEDGED", event_type="ack",
        broker_order_id=order_id,
    )
    return intent


def test_reconcile_updates_fill_from_verified_order_and_trade_books(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    create_acknowledged_intent(ledger)
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "orderstatus": "complete",
            "filledshares": "65",
        }],
        trades=[{"orderid": "ANGEL-1", "fillsize": "65"}],
        positions=[{"tradingsymbol": CONTRACT["symbol"], "netqty": "65"}],
    )

    result = coordinator.reconcile_broker_state(account_api=account)

    assert result["reconciled"][0]["state"] == "FILLED"
    assert result["positions_count"] == 1
    assert result["rms_available_cash"] == pytest.approx(1500.0)
    assert ledger.latest_verified_observation("orders")["payload"][0]["orderid"] == "ANGEL-1"


def test_unknown_without_broker_id_is_not_guess_matched(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    intent = ledger.create_intent(
        idempotency_key="unknown-order", mode="LIVE",
        instrument=CONTRACT["symbol"], side="BUY", quantity=65,
        order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(intent["id"], "UNKNOWN", event_type="timeout")

    result = coordinator.reconcile_broker_state(
        account_api=FakeAccountAPI(orders=[], trades=[])
    )

    assert result["manual_review"][0]["intent_id"] == intent["id"]
    assert ledger.unresolved_orders()[0]["state"] == "UNKNOWN"



def test_trade_book_alone_can_confirm_full_fill(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    create_acknowledged_intent(ledger)
    result = coordinator.reconcile_broker_state(
        account_api=FakeAccountAPI(
            orders=[],
            trades=[{"orderid": "ANGEL-1", "fillsize": "65"}],
        )
    )
    assert result["reconciled"][0]["state"] == "FILLED"



@pytest.mark.parametrize("account", [
    FakeAccountAPI(
        orders=[{"exchange": "NFO", "orderstatus": "open"}],
        trades=[], rms={"availablecash": "5000"},
    ),
    FakeAccountAPI(
        orders=[], trades=[],
        positions=[{"exchange": "NFO", "netqty": "65"}],
        rms={"availablecash": "5000"},
    ),
    FakeAccountAPI(orders=[], trades=[], rms={"availablecash": "100"}),
])
def test_account_preflight_blocks_pending_orders_positions_or_insufficient_cash(tmp_path, account):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)

    with pytest.raises(LiveOrderBlocked):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key="preflight-block", contract=CONTRACT,
            price=10.00, budget=1500, user_confirmed=True,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders() == []



def test_unverified_exchange_session_blocks_before_account_or_order_calls(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(orders=[], trades=[], rms={"availablecash": "5000"})
    coordinator, ledger = make_coordinator(
        tmp_path, api, account_api=account,
        entry_window_verifier=lambda _now: False,
    )

    with pytest.raises(LiveOrderBlocked, match="NSE F&O new-entry window"):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key="closed-session", contract=CONTRACT,
            price=10.00, budget=1500, user_confirmed=True,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders() == []



def test_confirmed_sell_closes_only_a_verified_long_nfo_position(tmp_path):
    api = FakeOrderAPI(result={"order_id": "ANGEL-SELL-1", "status": "SUBMITTED"})
    account = FakeAccountAPI(
        orders=[],
        trades=[],
        positions=[{
            "exchange": "NFO",
            "tradingsymbol": CONTRACT["symbol"],
            "netqty": "65",
        }],
        rms={"availablecash": "5000"},
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)

    result = coordinator.submit_confirmed_limit_sell(
        idempotency_key="live-exit-1",
        contract=CONTRACT,
        price=12.00,
        quantity=65,
        user_confirmed=True,
    )

    assert result["order_id"] == "ANGEL-SELL-1"
    assert api.calls == 1
    intent = ledger.unresolved_orders()[0]
    assert intent["side"] == "SELL"
    assert intent["quantity"] == 65
    assert intent["state"] == "ACKNOWLEDGED"


@pytest.mark.parametrize("positions,quantity", [
    ([], 65),
    ([{"exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65"}], 130),
    ([{"exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "-65"}], 65),
])
def test_sell_cannot_create_naked_or_oversized_position(tmp_path, positions, quantity):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[], trades=[], positions=positions,
        rms={"availablecash": "5000"},
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)

    with pytest.raises(LiveOrderBlocked):
        coordinator.submit_confirmed_limit_sell(
            idempotency_key="unsafe-live-exit",
            contract=CONTRACT,
            price=12.00,
            quantity=quantity,
            user_confirmed=True,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders() == []



def test_cancel_request_stays_pending_until_broker_confirms_cancel(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
        }],
        trades=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)

    result = coordinator.cancel_confirmed_order(
        intent_id=intent["id"], user_confirmed=True
    )

    assert result["cancel_requested"] is True
    assert ledger.unresolved_orders()[0]["state"] == "CANCEL_PENDING"
    account.orders = [{
        "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "cancelled",
        "filledshares": "0",
    }]
    coordinator.reconcile_broker_state(account_api=account)
    assert ledger.events(intent["id"])[-1]["to_state"] == "CANCELLED"


def test_cancel_requires_confirmation_and_known_open_order(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
        }],
        trades=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)

    with pytest.raises(LiveOrderBlocked, match="Explicit confirmation"):
        coordinator.cancel_confirmed_order(intent_id=intent["id"])
    assert api.calls == 0

    with pytest.raises(ValueError, match="whole number of contract lots"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=10.05, quantity=64, budget=1500, user_confirmed=True,
        )
    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"
    assert api.calls == 0

    account.orders[0]["orderstatus"] = "complete"
    with pytest.raises(LiveOrderBlocked, match="status is complete"):
        coordinator.cancel_confirmed_order(
            intent_id=intent["id"], user_confirmed=True
        )
    assert api.calls == 0



def test_modify_open_order_is_reconciled_after_broker_ack(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
            "filledshares": "0",
        }],
        trades=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)

    result = coordinator.modify_confirmed_limit_order(
        intent_id=intent["id"], contract=CONTRACT,
        price=10.05, quantity=65, budget=1500, user_confirmed=True,
    )

    assert result["modify_requested"] is True
    assert result["reconciliation"]["reconciled"][0]["state"] == "ACKNOWLEDGED"
    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"
    assert api.calls == 1


def test_modify_cannot_increase_quantity_or_touch_closed_orders(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
            "filledshares": "0",
        }],
        trades=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)

    with pytest.raises(LiveOrderBlocked, match="cannot increase"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=10.05, quantity=130, budget=1500, user_confirmed=True,
        )
    assert api.calls == 0

    account.orders[0]["orderstatus"] = "complete"
    with pytest.raises(LiveOrderBlocked, match="cannot be modified"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=10.05, quantity=65, budget=1500, user_confirmed=True,
        )
    assert api.calls == 0



def test_cancel_request_releases_if_fresh_order_book_still_shows_open(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
        }],
        trades=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)
    coordinator.cancel_confirmed_order(intent_id=intent["id"], user_confirmed=True)

    coordinator.reconcile_broker_state(account_api=account)

    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"



def test_cancelled_order_with_partial_fill_remains_position_managed(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    create_acknowledged_intent(ledger)
    result = coordinator.reconcile_broker_state(
        account_api=FakeAccountAPI(
            orders=[{
                "orderid": "ANGEL-1", "orderstatus": "cancelled",
                "filledshares": "30",
            }],
            trades=[{"orderid": "ANGEL-1", "fillsize": "30"}],
        )
    )
    assert result["reconciled"][0]["state"] == "PARTIALLY_FILLED"
    assert ledger.unresolved_orders()[0]["state"] == "PARTIALLY_FILLED"



def test_sell_order_modification_cannot_exceed_remaining_position(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-SELL-1", "exchange": "NFO",
            "orderstatus": "open", "filledshares": "20",
        }],
        trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"],
            "netqty": "40",
        }],
    )
    coordinator, ledger = make_coordinator(
        tmp_path, api, account_api=account,
        entry_window_verifier=lambda _now: False,
        session_verifier=lambda _now: True,
    )
    intent = ledger.create_intent(
        idempotency_key="sell-modify", mode="LIVE",
        instrument=CONTRACT["symbol"], side="SELL", quantity=65,
        order_type="LIMIT", limit_price=12.0, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(
        intent["id"], "ACKNOWLEDGED", event_type="ack",
        broker_order_id="ANGEL-SELL-1",
    )

    with pytest.raises(LiveOrderBlocked, match="remaining verified long position"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=11.95, quantity=65, user_confirmed=True,
        )
    assert api.calls == 0



@pytest.mark.parametrize("field,value,match", [
    ("source", "MEGABULL", "Angel One instrument master"),
    ("master_loaded_at", (datetime.now().astimezone() - timedelta(hours=25)).isoformat(), "master is stale"),
    ("master_verified_at", (datetime.now().astimezone() - timedelta(seconds=31)).isoformat(), "candidate is stale"),
])
def test_live_entry_requires_fresh_angel_master_contract(tmp_path, field, value, match):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    contract = dict(CONTRACT)
    contract[field] = value

    with pytest.raises(LiveOrderBlocked, match=match):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key=f"bad-master-{field}",
            contract=contract,
            price=10.00,
            budget=1500,
            user_confirmed=True,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders() == []



def test_sell_exit_does_not_depend_on_fresh_entry_signal(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[], trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    contract = dict(CONTRACT)
    contract["master_verified_at"] = (
        datetime.now().astimezone() - timedelta(minutes=5)
    ).isoformat()

    result = coordinator.submit_confirmed_limit_sell(
        idempotency_key="exit-after-old-signal",
        contract=contract,
        price=12.0,
        quantity=65,
        user_confirmed=True,
    )

    assert result["order_id"] == "ANGEL-1"
    assert api.calls == 1



def test_cancel_blocks_unknown_broker_order_status(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{"orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "mystery"}],
        trades=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)

    with pytest.raises(LiveOrderBlocked, match="status is mystery"):
        coordinator.cancel_confirmed_order(
            intent_id=intent["id"], user_confirmed=True
        )
    assert api.calls == 0
    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"



def test_reconciliation_does_not_guess_unknown_broker_status(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    intent = create_acknowledged_intent(ledger)
    result = coordinator.reconcile_broker_state(
        account_api=FakeAccountAPI(
            orders=[{"orderid": "ANGEL-1", "orderstatus": "mystery"}],
            trades=[],
        )
    )
    assert result["reconciled"] == []
    assert result["manual_review"][0]["reason"].startswith("Unrecognized broker order status")
    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"



def test_buy_order_modification_rechecks_available_cash(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
            "filledshares": "0",
        }],
        trades=[],
        rms={"availablecash": "100"},
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)

    with pytest.raises(LiveOrderBlocked, match="exceeds available cash"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=10.05, quantity=65, budget=1500, user_confirmed=True,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"



def test_sell_exit_remains_available_after_new_entry_cutoff(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[], trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(
        tmp_path, api, account_api=account,
        entry_window_verifier=lambda _now: False,
        session_verifier=lambda _now: True,
    )
    result = coordinator.submit_confirmed_limit_sell(
        idempotency_key="late-session-exit",
        contract=CONTRACT,
        price=12.0,
        quantity=65,
        user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-1"
    assert api.calls == 1



def test_buy_order_modification_is_blocked_after_entry_cutoff(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
            "filledshares": "0",
        }],
        trades=[],
    )
    coordinator, ledger = make_coordinator(
        tmp_path, api, account_api=account,
        entry_window_verifier=lambda _now: False,
        session_verifier=lambda _now: True,
    )
    intent = create_acknowledged_intent(ledger)

    with pytest.raises(LiveOrderBlocked, match="15:15 IST entry cutoff"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=10.05, quantity=65, budget=1500, user_confirmed=True,
        )

    assert api.calls == 0
    assert ledger.unresolved_orders()[0]["state"] == "ACKNOWLEDGED"



def test_stoploss_submission_requires_matching_long_position_and_records_order(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[], trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    result = coordinator.submit_confirmed_stoploss_sell(
        idempotency_key="protective-stop-1",
        contract=CONTRACT,
        trigger_price=9.50,
        limit_price=9.40,
        quantity=65,
        reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
        user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-1"
    assert api.calls == 1
    intent = ledger.unresolved_orders()[0]
    assert intent["side"] == "SELL"
    assert intent["order_type"] == "STOPLOSS_LIMIT"
    assert intent["state"] == "ACKNOWLEDGED"


def test_stoploss_submission_blocks_without_matching_long_position(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(orders=[], trades=[], positions=[])
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    with pytest.raises(LiveOrderBlocked, match="No matching open NFO position"):
        coordinator.submit_confirmed_stoploss_sell(
            idempotency_key="protective-stop-no-position",
            contract=CONTRACT,
            trigger_price=9.50,
            limit_price=9.40,
            quantity=65,
            reference_ltp=10.00,
            reference_quote_at=datetime.now().astimezone().isoformat(),
            user_confirmed=True,
        )
    assert api.calls == 0
    assert ledger.unresolved_orders() == []


def test_stoploss_cancellation_uses_broker_stoploss_variety(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
        }],
        trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = ledger.create_intent(
        idempotency_key="existing-stop", mode="LIVE",
        instrument=CONTRACT["symbol"], side="SELL", quantity=65,
        order_type="STOPLOSS_LIMIT", limit_price=9.40, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(intent["id"], "ACKNOWLEDGED", event_type="ack", broker_order_id="ANGEL-1")
    result = coordinator.cancel_confirmed_order(intent_id=intent["id"], user_confirmed=True)
    assert result["cancel_requested"] is True
    assert api.calls == 1



def test_stoploss_requires_explicit_confirmation(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[], trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    with pytest.raises(LiveOrderBlocked, match="protective stop-loss"):
        coordinator.submit_confirmed_stoploss_sell(
            idempotency_key="protective-stop-unconfirmed",
            contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
            quantity=65,
            reference_ltp=10.00,
            reference_quote_at=datetime.now().astimezone().isoformat(),
        )
    assert api.calls == 0
    assert ledger.unresolved_orders() == []


def test_normal_modify_path_cannot_modify_stoploss_intent(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
        }],
        trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = ledger.create_intent(
        idempotency_key="existing-stop-modify", mode="LIVE",
        instrument=CONTRACT["symbol"], side="SELL", quantity=65,
        order_type="STOPLOSS_LIMIT", limit_price=9.40, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(intent["id"], "ACKNOWLEDGED", event_type="ack", broker_order_id="ANGEL-1")
    with pytest.raises(LiveOrderBlocked, match="Only NORMAL LIMIT"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=9.45, quantity=65, user_confirmed=True,
        )
    assert api.calls == 0



def test_coordinator_can_attach_stoploss_with_entry_kill_switch_active(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[], trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    ledger.set_kill_switch(True, reason="emergency entry stop")
    result = coordinator.submit_confirmed_stoploss_sell(
        idempotency_key="protective-stop-under-kill",
        contract=CONTRACT,
        trigger_price=9.50,
        limit_price=9.40,
        quantity=65,
        reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
        user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-1"
    assert api.calls == 1
    assert ledger.kill_switch_active()



def test_local_stop_validation_failure_is_rejected_not_marked_unknown(tmp_path):
    api = FakeOrderAPI(error=ValueError("reference quote became stale"))
    coordinator, ledger = make_coordinator(tmp_path, api)
    with pytest.raises(ValueError, match="reference quote became stale"):
        coordinator.submit_confirmed_limit_buy(
            idempotency_key="local-validation-failure",
            contract=CONTRACT, price=10.00, budget=1500,
            user_confirmed=True,
        )
    assert ledger.unresolved_orders() == []
    assert ledger.events(1)[-1]["to_state"] == "REJECTED"

def test_local_modify_block_restores_prior_known_order_state(tmp_path):
    api = FakeOrderAPI(error=LiveOrderBlocked("live routing disabled"))
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO", "orderstatus": "open",
            "filledshares": "0",
        }],
        trades=[],
        positions=[],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    intent = create_acknowledged_intent(ledger)
    with pytest.raises(LiveOrderBlocked, match="live routing disabled"):
        coordinator.modify_confirmed_limit_order(
            intent_id=intent["id"], contract=CONTRACT,
            price=10.05, quantity=65, budget=1500, user_confirmed=True,
        )
    current = next(row for row in ledger.unresolved_orders() if row["id"] == intent["id"])
    assert current["state"] == "ACKNOWLEDGED"
    assert ledger.events(intent["id"])[-1]["event_type"] == "MODIFY_NOT_APPLIED"

def test_reconcile_closes_partial_buy_after_position_is_flat(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    partial_buy = ledger.create_intent(
        idempotency_key="partial-buy-close", mode="LIVE",
        instrument=CONTRACT["symbol"], side="BUY", quantity=130,
        order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(partial_buy["id"], "SUBMITTING", event_type="submit")
    ledger.transition(partial_buy["id"], "ACKNOWLEDGED", event_type="ack",
                       broker_order_id="ANGEL-BUY-PARTIAL")
    ledger.transition(partial_buy["id"], "PARTIALLY_FILLED", event_type="partial")

    exit_intent = ledger.create_intent(
        idempotency_key="partial-buy-close-exit", mode="LIVE",
        instrument=CONTRACT["symbol"], side="SELL", quantity=65,
        order_type="LIMIT", limit_price=9.5, allow_live=True,
        allow_exit_from_partial_fill=True,
    )
    ledger.transition(exit_intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(exit_intent["id"], "ACKNOWLEDGED", event_type="ack",
                      broker_order_id="ANGEL-SELL-CLOSE")

    account = FakeAccountAPI(
        orders=[
            {"orderid": "ANGEL-BUY-PARTIAL", "exchange": "NFO",
             "tradingsymbol": CONTRACT["symbol"], "orderstatus": "cancelled",
             "filledshares": "65"},
            {"orderid": "ANGEL-SELL-CLOSE", "exchange": "NFO",
             "tradingsymbol": CONTRACT["symbol"], "orderstatus": "complete",
             "filledshares": "65"},
        ],
        trades=[
            {"orderid": "ANGEL-BUY-PARTIAL", "fillsize": "65"},
            {"orderid": "ANGEL-SELL-CLOSE", "fillsize": "65"},
        ],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "0",
        }],
    )
    result = coordinator.reconcile_broker_state(account_api=account)
    closed = next(
        row for row in result["reconciled"]
        if row["intent_id"] == partial_buy["id"] and row["state"] == "CLOSED"
    )
    assert closed["state"] == "CLOSED"
    assert all(row["id"] != partial_buy["id"] for row in ledger.unresolved_orders())

def test_partial_fill_can_receive_protective_stoploss(tmp_path):
    api = FakeOrderAPI()
    account = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-BUY-PARTIAL", "exchange": "NFO",
            "orderstatus": "cancelled", "filledshares": "65",
        }],
        trades=[{"orderid": "ANGEL-BUY-PARTIAL", "fillsize": "65"}],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator, ledger = make_coordinator(tmp_path, api, account_api=account)
    partial = ledger.create_intent(
        idempotency_key="partial-buy-for-stop", mode="LIVE",
        instrument=CONTRACT["symbol"], side="BUY", quantity=130,
        order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(partial["id"], "SUBMITTING", event_type="submit")
    ledger.transition(partial["id"], "ACKNOWLEDGED", event_type="ack",
                       broker_order_id="ANGEL-BUY-PARTIAL")
    ledger.transition(partial["id"], "PARTIALLY_FILLED", event_type="partial")
    result = coordinator.submit_confirmed_stoploss_sell(
        idempotency_key="partial-position-stop", contract=CONTRACT,
        trigger_price=9.50, limit_price=9.40, quantity=65,
        reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
        user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-1"
    assert api.calls == 1

def test_stale_reconciliation_cannot_erase_previously_verified_partial_fill(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    intent = ledger.create_intent(
        idempotency_key="partial-fill-stale-snapshot", mode="LIVE",
        instrument=CONTRACT["symbol"], side="BUY", quantity=130,
        order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    ledger.transition(intent["id"], "SUBMITTING", event_type="submit")
    ledger.transition(intent["id"], "ACKNOWLEDGED", event_type="ack", broker_order_id="ANGEL-1")
    first = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO",
            "tradingsymbol": CONTRACT["symbol"], "orderstatus": "cancelled",
            "filledshares": "65",
        }],
        trades=[{"orderid": "ANGEL-1", "fillsize": "65"}],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator.reconcile_broker_state(account_api=first)
    assert ledger.unresolved_orders()[0]["state"] == "PARTIALLY_FILLED"

    stale = FakeAccountAPI(
        orders=[{
            "orderid": "ANGEL-1", "exchange": "NFO",
            "tradingsymbol": CONTRACT["symbol"], "orderstatus": "cancelled",
            "filledshares": "0",
        }],
        trades=[],
        positions=[{
            "exchange": "NFO", "tradingsymbol": CONTRACT["symbol"], "netqty": "65",
        }],
    )
    coordinator.reconcile_broker_state(account_api=stale)
    row = next(item for item in ledger.unresolved_orders() if item["id"] == intent["id"])
    assert row["state"] == "PARTIALLY_FILLED"

def test_reconcile_abandons_created_intent_without_broker_submission(tmp_path):
    api = FakeOrderAPI()
    coordinator, ledger = make_coordinator(tmp_path, api)
    intent = ledger.create_intent(
        idempotency_key="crash-before-submit", mode="LIVE",
        instrument=CONTRACT["symbol"], side="BUY", quantity=65,
        order_type="LIMIT", limit_price=10.0, allow_live=True,
    )
    assert ledger.unresolved_orders()[0]["state"] == "CREATED"

    account = FakeAccountAPI(orders=[], trades=[], positions=[], rms={"availablecash": "1500"})
    result = coordinator.reconcile_broker_state(account_api=account)

    assert result["reconciled"] == [{
        "intent_id": intent["id"],
        "order_id": None,
        "state": "REJECTED",
        "reason": "Abandoned before broker submission.",
    }]
    assert ledger.unresolved_orders() == []
    assert ledger.events(intent["id"])[-1]["event_type"] == "ABANDONED_BEFORE_BROKER_SUBMISSION"
    assert api.calls == 0
