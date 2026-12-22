from __future__ import annotations

import requests
import pytest

from tools.run_readonly_worker import _angel_login


def test_worker_login_posts_once_and_returns_only_jwt(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"status": True, "data": {"jwtToken": "test-jwt", "feedToken": "unused"}}

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return Response()

    monkeypatch.setattr(requests, "post", fake_post)
    result = _angel_login(
        api_key="api-test",
        client_code="client-test",
        mpin="mpin-test",
        totp="123456",
        local_ip="192.0.2.10",
        public_ip="2001:db8::10",
        mac_address="00:11:22:33:44:55",
    )

    assert result == "test-jwt"
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url.endswith("/loginByPassword")
    assert kwargs["timeout"] == (5, 20)
    assert kwargs["json"] == {
        "clientcode": "client-test",
        "password": "mpin-test",
        "totp": "123456",
    }
    assert kwargs["headers"]["X-ClientPublicIP"] == "2001:db8::10"
    assert "Authorization" not in kwargs["headers"]


def test_worker_login_rejects_invalid_auth_response(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"status": False, "message": "login rejected"}

    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: Response())

    with pytest.raises(RuntimeError, match="login rejected"):
        _angel_login(
            api_key="api-test",
            client_code="client-test",
            mpin="mpin-test",
            totp="123456",
            local_ip="192.0.2.10",
            public_ip="2001:db8::10",
            mac_address="00:11:22:33:44:55",
        )


def test_worker_login_rejects_success_without_jwt(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"status": True, "data": {"feedToken": "not-a-jwt"}}

    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: Response())

    with pytest.raises(RuntimeError, match="did not contain a session token"):
        _angel_login(
            api_key="api-test",
            client_code="client-test",
            mpin="mpin-test",
            totp="123456",
            local_ip="192.0.2.10",
            public_ip="2001:db8::10",
            mac_address="00:11:22:33:44:55",
        )
