from __future__ import annotations

import json

import pytest

from tools.run_readonly_worker import _angel_login


class FakeTransport:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def post_authentication(self, payload, headers):
        self.calls.append((payload, headers))
        self_payload = self.payload
        class Response:
            status = 200
            data = json.dumps(self_payload).encode("utf-8")
        return Response()


def _call_login(transport):
    return _angel_login(
        transport=transport,
        api_key="api-test",
        client_code="client-test",
        mpin="mpin-test",
        totp="123456",
        local_ip="192.0.2.10",
        public_ip="2001:db8::10",
        mac_address="00:11:22:33:44:55",
    )


def test_worker_login_uses_proxy_transport_once_and_returns_only_jwt():
    transport = FakeTransport({
        "status": True,
        "data": {"jwtToken": "test-jwt", "feedToken": "unused"},
    })

    assert _call_login(transport) == "test-jwt"
    assert len(transport.calls) == 1
    payload, headers = transport.calls[0]
    assert payload == {
        "clientcode": "client-test",
        "password": "mpin-test",
        "totp": "123456",
    }
    assert headers["X-ClientPublicIP"] == "2001:db8::10"
    assert "Authorization" not in headers


def test_worker_login_rejects_invalid_auth_response():
    transport = FakeTransport({"status": False, "message": "login rejected"})

    with pytest.raises(RuntimeError, match="authentication was rejected"):
        _call_login(transport)


def test_worker_login_rejects_success_without_jwt():
    transport = FakeTransport({"status": True, "data": {"feedToken": "not-a-jwt"}})

    with pytest.raises(RuntimeError, match="did not contain a session token"):
        _call_login(transport)


def test_worker_login_rejects_non_200_response():
    transport = FakeTransport({"status": True, "data": {"jwtToken": "test-jwt"}})

    def failed_post(payload, headers):
        class Response:
            status = 403
            data = b""
        return Response()

    transport.post_authentication = failed_post
    with pytest.raises(RuntimeError, match="HTTP 200"):
        _call_login(transport)
