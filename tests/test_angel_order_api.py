from types import SimpleNamespace
from datetime import date, datetime, timedelta
from contextlib import contextmanager
from threading import Event, Thread
import json

import pytest

from backend.execution_safety import ExecutionLedger
from backend.angel_order_api import (
    AngelOneOrderAPI,
    AngelOneSession,
    LiveOrderBlocked,
    OrderRejected,
    OrderSubmissionUncertain,
    build_nfo_limit_order,
    build_nfo_stoploss_sell_order,
)


CONTRACT = {
    "symbol": "NIFTY2612424000CE",
    "token": "123456",
    "expiry": "24DEC2026",
    "lot_size": 65,
    "tick_size": 0.05,
}


class KillSwitch:
    def __init__(self, active=False):
        self.active = active

    def kill_switch_active(self):
        return self.active

    @contextmanager
    def buy_submission_guard(self):
        yield not self.active


class FakeTransport:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def verify_egress_ipv6(self):
        return {"observed_ipv6": "2001:db8::1", "matches_configured": True}

    def post_order(self, path, payload, headers):
        self.calls.append((path, payload, headers))
        if self.error:
            raise self.error
        return self.response


def session():
    return AngelOneSession(
        api_key="api", client_code="client", jwt_token="jwt",
        client_local_ip="192.0.2.10", client_public_ip="2001:db8::1",
        mac_address="00:11:22:33:44:55",
    )


def valid_payload():
    return {
        "contract": CONTRACT, "side": "BUY", "price": 10.00, "budget": 1500
    }


def test_builds_one_lot_nfo_limit_order_within_budget():
    payload = valid_payload()
    order = build_nfo_limit_order(**payload)
    assert order["exchange"] == "NFO"
    assert order["ordertype"] == "LIMIT"
    assert order["quantity"] == "65"
    assert order["transactiontype"] == "BUY"


def test_rejects_budget_excess():
    with pytest.raises(ValueError, match="90% budget cap"):
        build_nfo_limit_order(
            contract=CONTRACT, side="BUY", price=21.00, budget=1500
        )


def test_rejects_wrong_tick_size():
    with pytest.raises(ValueError, match="tick size"):
        build_nfo_limit_order(
            contract=CONTRACT, side="BUY", price=10.03, budget=1500
        )


def test_builds_position_closing_sell_and_rejects_non_lot_quantity():
    order = build_nfo_limit_order(
        contract=CONTRACT, side="SELL", price=10, quantity=65
    )
    assert order["transactiontype"] == "SELL"
    assert order["quantity"] == "65"
    with pytest.raises(ValueError, match="whole number of contract lots"):
        build_nfo_limit_order(
            contract=CONTRACT, side="SELL", price=10, quantity=66
        )


def test_rejects_non_option_contracts():
    invalid = dict(CONTRACT, symbol="NIFTY-EQ")
    with pytest.raises(ValueError, match="index-option"):
        build_nfo_limit_order(
            contract=invalid, side="BUY", price=10, budget=1500
        )


def test_live_disabled_by_default_never_calls_transport():
    transport = FakeTransport()
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=False,
    )
    with pytest.raises(LiveOrderBlocked, match="disabled"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert transport.calls == []


def test_kill_switch_and_missing_confirmation_block_submission():
    transport = FakeTransport()
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=True,
    )
    with pytest.raises(LiveOrderBlocked, match="kill switch"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    api.kill_switch = KillSwitch(False)
    with pytest.raises(LiveOrderBlocked, match="confirmation"):
        api.place_limit_order(**valid_payload())
    assert transport.calls == []


def test_buy_is_blocked_if_kill_switch_activates_during_egress_check():
    transport = FakeTransport()
    switch = KillSwitch(False)
    def activate_switch():
        switch.active = True
        return {
            "observed_ipv6": session().client_public_ip,
            "matches_configured": True,
        }
    transport.verify_egress_ipv6 = activate_switch
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=switch,
        live_enabled=True,
    )
    with pytest.raises(LiveOrderBlocked, match="became active"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert transport.calls == []


def test_http_non_200_explicit_rejection_is_terminal():
    response = SimpleNamespace(
        status=400,
        data=json.dumps({"status": False, "message": "Insufficient funds"}).encode(),
    )
    api = AngelOneOrderAPI(
        session=session(), transport=FakeTransport(response=response),
        kill_switch=KillSwitch(), live_enabled=True,
    )
    with pytest.raises(OrderRejected, match="Insufficient funds"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)


def test_successful_response_returns_broker_order_id():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-123"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    result = api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert result["order_id"] == "ANGEL-123"
    assert len(transport.calls) == 1


def test_transport_error_is_uncertain_and_never_retried():
    transport = FakeTransport(error=TimeoutError("simulated timeout"))
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    with pytest.raises(OrderSubmissionUncertain, match="Reconcile"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert len(transport.calls) == 1


def test_rejects_expired_contract():
    expired = dict(CONTRACT, expiry=date.today() - timedelta(days=1))
    with pytest.raises(ValueError, match="Expired"):
        build_nfo_limit_order(
            contract=expired, side="BUY", price=10, budget=1500
        )



def test_session_rejects_invalid_ip_and_mac_headers():
    with pytest.raises(ValueError, match="public IP"):
        AngelOneSession(
            api_key="api", client_code="client", jwt_token="jwt",
            client_local_ip="192.0.2.10", client_public_ip="not-an-ip",
            mac_address="00:11:22:33:44:55",
        ).headers()
    with pytest.raises(ValueError, match="MAC address"):
        AngelOneSession(
            api_key="api", client_code="client", jwt_token="jwt",
            client_local_ip="192.0.2.10", client_public_ip="198.51.100.10",
            mac_address="not-a-mac",
        ).headers()


def test_parseable_broker_rejection_is_distinguished_from_uncertain():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": False, "message": "RMS: insufficient funds",
            "errorcode": "AB101",
        }).encode(),
    )
    api = AngelOneOrderAPI(
        session=session(), transport=FakeTransport(response=response),
        kill_switch=KillSwitch(), live_enabled=True,
    )
    with pytest.raises(OrderRejected, match="insufficient funds"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)



def test_static_egress_mismatch_blocks_before_post():
    transport = FakeTransport(response=SimpleNamespace(status=200, data=b'{}'))
    transport.verify_egress_ipv6 = lambda: {
        "observed_ipv6": "2001:db8::2", "matches_configured": False
    }
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    with pytest.raises(LiveOrderBlocked, match="egress"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert transport.calls == []



def test_live_sell_limit_order_sends_sell_transaction_type():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-SELL-123"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    result = api.place_limit_order(
        contract=CONTRACT, side="SELL", price=12.00,
        quantity=65, user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-SELL-123"
    assert transport.calls[0][1]["transactiontype"] == "SELL"



def test_cancel_is_allowed_with_live_routing_enabled_and_kill_switch_on():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-CANCEL-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=True,
    )
    result = api.cancel_order(order_id="ANGEL-CANCEL-1", user_confirmed=True)
    assert result["order_id"] == "ANGEL-CANCEL-1"
    path, payload, _headers = transport.calls[0]
    assert path.endswith("/cancelOrder")
    assert payload == {"variety": "NORMAL", "orderid": "ANGEL-CANCEL-1"}



def test_cancel_is_blocked_when_live_routing_is_disabled():
    transport = FakeTransport()
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=False,
    )
    with pytest.raises(LiveOrderBlocked, match="disabled"):
        api.cancel_order(order_id="ANGEL-CANCEL-LOCKED", user_confirmed=True)
    assert transport.calls == []


def test_modify_requires_live_gate_and_uses_verified_contract_fields():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-MODIFY-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    result = api.modify_limit_order(
        order_id="ANGEL-MODIFY-1", contract=CONTRACT, side="BUY",
        price=10.05, quantity=65, budget=1500, user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-MODIFY-1"
    path, payload, _headers = transport.calls[0]
    assert path.endswith("/modifyOrder")
    assert payload["orderid"] == "ANGEL-MODIFY-1"
    assert payload["quantity"] == "65"
    assert payload["price"] == "10.05"



def test_static_ipv6_comparison_accepts_equivalent_compressed_forms():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-IPV6-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    angel_session = AngelOneSession(
        api_key="api", client_code="client", jwt_token="jwt",
        client_local_ip="192.0.2.10",
        client_public_ip="2001:0db8:0000:0000:0000:0000:0000:0001",
        mac_address="00:11:22:33:44:55",
    )
    api = AngelOneOrderAPI(
        session=angel_session, transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    result = api.place_limit_order(
        contract=CONTRACT, side="BUY", price=10.0,
        budget=1500, user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-IPV6-1"



def test_builds_nfo_broker_stoploss_sell_limit():
    payload = build_nfo_stoploss_sell_order(
        contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
        quantity=65, reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
    )
    assert payload["variety"] == "STOPLOSS"
    assert payload["ordertype"] == "STOPLOSS_LIMIT"
    assert payload["transactiontype"] == "SELL"
    assert payload["triggerprice"] == "9.50"
    assert payload["price"] == "9.40"
    assert payload["quantity"] == "65"


@pytest.mark.parametrize("trigger,limit", [(9.40, 9.50), (9.50, 9.50), (9.53, 9.40)])
def test_stoploss_rejects_wrong_price_relationship_or_tick(trigger, limit):
    with pytest.raises(ValueError):
        build_nfo_stoploss_sell_order(
            contract=CONTRACT, trigger_price=trigger, limit_price=limit,
            quantity=65, reference_ltp=10.00,
            reference_quote_at=datetime.now().astimezone().isoformat(),
        )


def test_stoploss_requires_whole_lots_and_future_expiry():
    with pytest.raises(ValueError, match="whole number of contract lots"):
        build_nfo_stoploss_sell_order(
            contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
            quantity=64, reference_ltp=10.00,
            reference_quote_at=datetime.now().astimezone().isoformat(),
        )
    expired = dict(CONTRACT, expiry=(date.today() - timedelta(days=1)).strftime("%d%b%Y").upper())
    with pytest.raises(ValueError, match="Expired"):
        build_nfo_stoploss_sell_order(
            contract=expired, trigger_price=9.50, limit_price=9.40,
            quantity=65, reference_ltp=10.00,
            reference_quote_at=datetime.now().astimezone().isoformat(),
        )


def test_places_stoploss_limit_through_broker_stoploss_variety():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-SL-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    result = api.place_stoploss_limit_order(
        contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
        quantity=65, reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
        user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-SL-1"
    assert transport.calls[0][1]["variety"] == "STOPLOSS"


def test_stoploss_cancel_uses_stoploss_variety():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-SL-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=True,
    )
    api.cancel_order(order_id="ANGEL-SL-1", variety="STOPLOSS", user_confirmed=True)
    assert transport.calls[0][1] == {"variety": "STOPLOSS", "orderid": "ANGEL-SL-1"}



def test_stoploss_confirmation_is_required_even_when_entry_kill_switch_is_on():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-SL-CONFIRM-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=True,
    )
    args = dict(
        contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
        quantity=65, reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
    )
    result = api.place_stoploss_limit_order(**args, user_confirmed=True)
    assert result["order_id"] == "ANGEL-SL-CONFIRM-1"
    with pytest.raises(LiveOrderBlocked, match="confirmation"):
        api.place_stoploss_limit_order(**args)
    assert len(transport.calls) == 1


def test_stoploss_rejects_stale_reference_quote():
    with pytest.raises(ValueError, match="stale"):
        build_nfo_stoploss_sell_order(
            contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
            quantity=65, reference_ltp=10.00,
            reference_quote_at=(datetime.now().astimezone() - timedelta(seconds=11)).isoformat(),
        )


def test_stoploss_rejects_trigger_at_or_above_reference_ltp():
    with pytest.raises(ValueError, match="limit < trigger <"):
        build_nfo_stoploss_sell_order(
            contract=CONTRACT, trigger_price=10.00, limit_price=9.40,
            quantity=65, reference_ltp=10.00,
            reference_quote_at=datetime.now().astimezone().isoformat(),
        )



def test_protective_stoploss_is_allowed_when_entry_kill_switch_is_on():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-SL-KILL-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=True,
    )
    result = api.place_stoploss_limit_order(
        contract=CONTRACT, trigger_price=9.50, limit_price=9.40,
        quantity=65, reference_ltp=10.00,
        reference_quote_at=datetime.now().astimezone().isoformat(),
        user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-SL-KILL-1"
    assert len(transport.calls) == 1


def test_position_closing_sell_limit_is_allowed_when_entry_kill_switch_is_on():
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-EXIT-KILL-1"},
        }).encode(),
    )
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(True),
        live_enabled=True,
    )
    result = api.place_limit_order(
        contract=CONTRACT, side="SELL", price=12.00,
        quantity=65, user_confirmed=True,
    )
    assert result["order_id"] == "ANGEL-EXIT-KILL-1"
    assert transport.calls[0][1]["transactiontype"] == "SELL"

@pytest.mark.parametrize("response", [
    SimpleNamespace(status="not-a-number", data=b'{"status":true,"data":{"orderid":"X"}}'),
    SimpleNamespace(status=200, data=b'{"status":true,"data":[]}'),
    SimpleNamespace(status=200, data=b'[]'),
])
def test_malformed_post_response_is_uncertain_not_retryable(response):
    transport = FakeTransport(response=response)
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
        live_enabled=True,
    )
    with pytest.raises(OrderSubmissionUncertain):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert len(transport.calls) == 1

def test_environment_variable_cannot_unlock_live_order_routing(monkeypatch):
    monkeypatch.setenv("ITD_LIVE_ORDER_ROUTING_ENABLED", "true")
    transport = FakeTransport()
    api = AngelOneOrderAPI(
        session=session(), transport=transport, kill_switch=KillSwitch(),
    )
    with pytest.raises(LiveOrderBlocked, match="disabled"):
        api.place_limit_order(**valid_payload(), user_confirmed=True)
    assert transport.calls == []



def test_kill_switch_activation_serializes_after_in_flight_buy_post(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.sqlite3")
    ledger.set_kill_switch(False, reason="test setup")
    post_started = Event()
    release_post = Event()
    switch_finished = Event()
    response = SimpleNamespace(
        status=200,
        data=json.dumps({
            "status": True, "message": "SUCCESS",
            "data": {"orderid": "ANGEL-LOCK-1"},
        }).encode(),
    )

    class BlockingTransport(FakeTransport):
        def post_order(self, path, payload, headers):
            self.calls.append((path, payload, headers))
            post_started.set()
            assert release_post.wait(timeout=5)
            return response

    api = AngelOneOrderAPI(
        session=session(), transport=BlockingTransport(),
        kill_switch=ledger, live_enabled=True,
    )
    buy_result = []
    buy_thread = Thread(
        target=lambda: buy_result.append(
            api.place_limit_order(**valid_payload(), user_confirmed=True)
        )
    )
    buy_thread.start()
    assert post_started.wait(timeout=5)

    def activate_kill_switch():
        ledger.set_kill_switch(True, reason="emergency stop test")
        switch_finished.set()

    switch_thread = Thread(target=activate_kill_switch)
    switch_thread.start()
    # The kill switch cannot become active halfway through the guarded POST.
    assert not switch_finished.wait(timeout=0.1)
    release_post.set()
    buy_thread.join(timeout=5)
    switch_thread.join(timeout=5)

    assert not buy_thread.is_alive()
    assert not switch_thread.is_alive()
    assert buy_result[0]["order_id"] == "ANGEL-LOCK-1"
    assert switch_finished.is_set()
    assert ledger.kill_switch_active() is True
