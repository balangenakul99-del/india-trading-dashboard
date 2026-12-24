import json
import pytest

from backend.zeroip_proxy import (
    ALLOWED_ACCOUNT_READ_PATHS,
    ALLOWED_ORDER_PATHS,
    ZeroIPConfig,
    ZeroIPOrderTransport,
)


class FakePool:
    def __init__(self):
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"status": 200}


def config(**overrides):
    values = {
        "bearer_token": "test-secret",
        "ipv6_address": "2001:db8::1234",
    }
    values.update(overrides)
    return ZeroIPConfig(**values)


def test_config_requires_valid_ipv6_and_secret():
    with pytest.raises(ValueError, match="IPv6"):
        config(ipv6_address="192.0.2.10")
    with pytest.raises(ValueError, match="valid IPv6"):
        config(ipv6_address="not-an-ip")
    with pytest.raises(ValueError, match="bearer token"):
        config(bearer_token=" ")


def test_environment_config_requires_both_values():
    with pytest.raises(RuntimeError, match="ZEROIP_PROXY_TOKEN"):
        ZeroIPConfig.from_env({})
    loaded = ZeroIPConfig.from_env({
        "ZEROIP_PROXY_TOKEN": "secret",
        "ZEROIP_IPV6": "2001:db8::1",
    })
    assert loaded.ipv6_address == "2001:db8::1"


def test_probe_is_head_only_and_does_not_call_an_order_endpoint():
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    result = transport.probe()
    assert result == {"status": 200}
    args, kwargs = pool.calls[0]
    assert args[:2] == ("HEAD", "https://apiconnect-v2.angelone.in/")
    assert kwargs["retries"] is False
    assert kwargs["redirect"] is False


def test_egress_ipv6_check_uses_diagnostic_get_and_compares_address():
    class EchoResponse:
        status = 200
        data = b"2001:db8::1234"

    class EchoPool:
        def __init__(self):
            self.calls = []

        def request(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return EchoResponse()

    pool = EchoPool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    result = transport.verify_egress_ipv6()
    assert result == {
        "observed_ipv6": "2001:db8::1234",
        "matches_configured": True,
    }
    args, kwargs = pool.calls[0]
    assert args[:2] == ("GET", "https://api64.ipify.org")
    assert kwargs["retries"] is False
    assert kwargs["redirect"] is False


@pytest.mark.parametrize("path", sorted(ALLOWED_ORDER_PATHS))
def test_order_post_uses_only_allowlisted_path_and_no_retry(path):
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    transport.post_order(path, {"variety": "NORMAL"}, {"Authorization": "Bearer angel"})
    args, kwargs = pool.calls[0]
    assert args[0] == "POST"
    assert args[1] == "https://apiconnect-v2.angelone.in" + path
    assert kwargs["retries"] is False
    assert kwargs["redirect"] is False
    assert json.loads(kwargs["body"]) == {"variety": "NORMAL"}
    assert "Proxy-Authorization" not in kwargs["headers"]
    assert "X-Snipy-Proxy-IPv6" not in kwargs["headers"]


def test_non_order_paths_and_methods_are_not_exposed():
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    with pytest.raises(ValueError, match="Only Angel One"):
        transport.post_order("/rest/secure/angelbroking/order/v1/getOrderBook",
                             {}, {"Authorization": "Bearer angel"})
    assert pool.calls == []


def test_proxy_headers_are_configured_on_proxy_manager_only(monkeypatch):
    import backend.zeroip_proxy as module

    captured = {}

    def fake_manager(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakePool()

    monkeypatch.setattr(module.urllib3, "ProxyManager", fake_manager)
    ZeroIPOrderTransport(config())
    assert captured["url"] == "https://zeroip.snipy.in:8443"
    assert captured["proxy_headers"] == {
        "Proxy-Authorization": "Bearer test-secret",
        "X-Snipy-Proxy-IPv6": "2001:db8::1234",
    }
    assert captured["cert_reqs"] == "CERT_REQUIRED"
    assert captured["retries"] is False


def test_proxy_credentials_cannot_be_passed_as_origin_headers():
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    with pytest.raises(ValueError, match="Proxy credentials"):
        transport.post_order(
            next(iter(ALLOWED_ORDER_PATHS)), {},
            {"Authorization": "Bearer angel", "Proxy-Authorization": "Bearer leak"},
        )
    assert pool.calls == []


def test_streamlit_secrets_loader_reads_only_named_secret_keys():
    loaded = ZeroIPConfig.from_streamlit_secrets({
        "ZEROIP_PROXY_TOKEN": "streamlit-secret",
        "ZEROIP_IPV6": "2001:db8::99",
    })
    assert loaded.bearer_token == "streamlit-secret"
    assert loaded.ipv6_address == "2001:db8::99"
    with pytest.raises(RuntimeError, match="Streamlit App Secrets"):
        ZeroIPConfig.from_streamlit_secrets({})



@pytest.mark.parametrize("path", sorted(ALLOWED_ACCOUNT_READ_PATHS))
def test_account_read_uses_only_allowlisted_get_paths(path):
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    result = transport.get_account_data(path, {"Authorization": "Bearer jwt"})
    assert result == {"status": 200}
    args, kwargs = pool.calls[0]
    assert args[0] == "GET"
    assert args[1].endswith(path)
    assert kwargs["retries"] is False
    assert kwargs["redirect"] is False


def test_account_read_rejects_unlisted_paths_and_proxy_credentials():
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    with pytest.raises(ValueError, match="allowlisted"):
        transport.get_account_data("/rest/secure/angelbroking/order/v1/placeOrder", {
            "Authorization": "Bearer jwt"
        })
    with pytest.raises(ValueError, match="Proxy credentials"):
        transport.get_account_data(
            "/rest/secure/angelbroking/order/v1/getOrderBook",
            {"Proxy-Authorization": "Bearer leaked"},
        )
    assert pool.calls == []

def test_authentication_post_uses_exact_login_path_and_no_retry():
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    transport.post_authentication(
        {"clientcode": "client", "password": "mpin", "totp": "123456"},
        {"X-PrivateKey": "api", "X-ClientPublicIP": "2001:db8::1"},
    )
    args, kwargs = pool.calls[0]
    assert args[0] == "POST"
    assert args[1].endswith("/rest/auth/angelbroking/user/v1/loginByPassword")
    assert kwargs["retries"] is False
    assert kwargs["redirect"] is False
    assert json.loads(kwargs["body"])["clientcode"] == "client"
    assert "Proxy-Authorization" not in kwargs["headers"]


def test_authentication_rejects_proxy_credentials_in_origin_headers():
    pool = FakePool()
    transport = ZeroIPOrderTransport(config(), proxy_manager=pool)
    with pytest.raises(ValueError, match="Proxy credentials"):
        transport.post_authentication(
            {"clientcode": "client"},
            {"Proxy-Authorization": "Bearer leaked"},
        )
    assert pool.calls == []
