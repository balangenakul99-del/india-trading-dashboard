"""Allowlisted Angel One HTTPS CONNECT transport for Snipy Zero IP.

The transport exposes one login POST, read-only account GETs, and separately
allowlisted order actions. Proxy credentials are used only as CONNECT headers
and are never attached to the Angel One request.
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from typing import Mapping, Optional
from urllib.parse import urlsplit

import urllib3
from urllib3.util import Timeout


ANGEL_V2_ORIGIN = "https://apiconnect-v2.angelone.in"
ANGEL_LOGIN_PATH = "/rest/auth/angelbroking/user/v1/loginByPassword"
ZERO_IP_PROXY = "https://zeroip.snipy.in:8443"
ALLOWED_ACCOUNT_READ_PATHS = frozenset({
    "/rest/secure/angelbroking/order/v1/getOrderBook",
    "/rest/secure/angelbroking/order/v1/getTradeBook",
    "/rest/secure/angelbroking/order/v1/getPosition",
    "/rest/secure/angelbroking/user/v1/getRMS",
})
ALLOWED_ORDER_PATHS = frozenset({
    "/rest/secure/angelbroking/order/v1/placeOrder",
    "/rest/secure/angelbroking/order/v1/modifyOrder",
    "/rest/secure/angelbroking/order/v1/cancelOrder",
})


@dataclass(frozen=True)
class ZeroIPConfig:
    bearer_token: str
    ipv6_address: str
    proxy_url: str = ZERO_IP_PROXY
    connect_timeout: float = 5.0
    read_timeout: float = 10.0

    def __post_init__(self):
        if not isinstance(self.bearer_token, str) or not self.bearer_token.strip():
            raise ValueError("Zero IP bearer token is required.")
        try:
            parsed = ipaddress.ip_address(self.ipv6_address)
        except ValueError as exc:
            raise ValueError("ZEROIP_IPV6 must be a valid IPv6 address.") from exc
        if parsed.version != 6:
            raise ValueError("ZEROIP_IPV6 must be an IPv6 address.")
        proxy = urlsplit(self.proxy_url)
        if proxy.scheme != "https" or not proxy.hostname or not proxy.port:
            raise ValueError("Zero IP proxy must be an https:// host:port CONNECT proxy.")
        if proxy.username or proxy.password or proxy.query or proxy.fragment:
            raise ValueError("Do not embed credentials or extra parameters in the proxy URL.")
        if self.connect_timeout <= 0 or self.read_timeout <= 0:
            raise ValueError("Proxy timeouts must be positive.")

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "ZeroIPConfig":
        env = os.environ if environ is None else environ
        token = env.get("ZEROIP_PROXY_TOKEN", "").strip()
        ipv6 = env.get("ZEROIP_IPV6", "").strip()
        if not token or not ipv6:
            raise RuntimeError(
                "Configure ZEROIP_PROXY_TOKEN and ZEROIP_IPV6 in the deployment secrets."
            )
        return cls(bearer_token=token, ipv6_address=ipv6)

    @classmethod
    def from_streamlit_secrets(cls, secrets) -> "ZeroIPConfig":
        """Load root-level ZEROIP_* keys from a Streamlit secrets mapping."""
        token = str(secrets.get("ZEROIP_PROXY_TOKEN", "")).strip()
        ipv6 = str(secrets.get("ZEROIP_IPV6", "")).strip()
        if not token or not ipv6:
            raise RuntimeError(
                "Add ZEROIP_PROXY_TOKEN and ZEROIP_IPV6 to Streamlit App Secrets."
            )
        return cls(bearer_token=token, ipv6_address=ipv6)


class ZeroIPOrderTransport:
    """Send only exact allowlisted Angel One requests through the Zero IP tunnel.

    Authentication and order POSTs are never retried. An ambiguous order POST
    must be reconciled against Angel One's order book before any new order.
    """

    def __init__(self, config: ZeroIPConfig, *, proxy_manager=None):
        self.config = config
        # Snipy documents an HTTPS proxy endpoint. urllib3 establishes TLS
        # to the proxy first, then issues CONNECT; proxy headers stay on that hop.
        self._proxy_headers = {
            "Proxy-Authorization": f"Bearer {config.bearer_token}",
            "X-Snipy-Proxy-IPv6": config.ipv6_address,
        }
        self._pool = proxy_manager or urllib3.ProxyManager(
            config.proxy_url,
            proxy_headers=self._proxy_headers,
            cert_reqs="CERT_REQUIRED",
            retries=False,
        )

    def probe(self):
        """Perform a non-order HEAD request to verify proxy CONNECT + TLS.

        Any HTTP response (including 4xx/5xx) proves that the HTTPS request
        reached the Angel One host; callers must inspect the status separately.
        """
        return self._pool.request(
            "HEAD",
            ANGEL_V2_ORIGIN + "/",
            headers={"User-Agent": "IndiaTradingDesk-ZeroIP-probe/1.0"},
            timeout=Timeout(connect=self.config.connect_timeout,
                            read=self.config.read_timeout),
            retries=False,
            redirect=False,
        )

    def verify_egress_ipv6(self):
        """Return the IP observed by an external echo service through this proxy.

        This is a diagnostic GET only; it does not contact an order endpoint.
        """
        response = self._pool.request(
            "GET",
            "https://api64.ipify.org",
            headers={"User-Agent": "IndiaTradingDesk-ZeroIP-probe/1.0"},
            timeout=Timeout(connect=self.config.connect_timeout,
                            read=self.config.read_timeout),
            retries=False,
            redirect=False,
        )
        if int(response.status) != 200:
            raise RuntimeError(f"IP echo service returned HTTP {response.status}.")
        observed = response.data.decode("ascii", errors="strict").strip()
        try:
            parsed = ipaddress.ip_address(observed)
        except ValueError as exc:
            raise RuntimeError("IP echo service did not return a valid IP address.") from exc
        if parsed.version != 6:
            raise RuntimeError("Proxy egress did not present an IPv6 address.")
        expected = ipaddress.ip_address(self.config.ipv6_address)
        return {"observed_ipv6": str(parsed), "matches_configured": parsed == expected}

    def post_authentication(self, payload: Mapping, angel_headers: Mapping):
        """POST only Angel One's password/TOTP login endpoint through Zero IP."""
        if not isinstance(payload, Mapping):
            raise TypeError("Angel One login payload must be a mapping.")
        if not isinstance(angel_headers, Mapping) or not angel_headers:
            raise ValueError("Angel One login headers are required.")
        headers = dict(angel_headers)
        forbidden = {"proxy-authorization", "x-snipy-proxy-ipv6"}
        if forbidden.intersection(str(key).lower() for key in headers):
            raise ValueError("Proxy credentials must not be supplied as origin headers.")
        headers["Content-Type"] = "application/json"
        import json
        body = json.dumps(dict(payload), separators=(",", ":"), allow_nan=False).encode("utf-8")
        return self._pool.request(
            "POST",
            ANGEL_V2_ORIGIN + ANGEL_LOGIN_PATH,
            body=body,
            headers=headers,
            timeout=Timeout(connect=self.config.connect_timeout,
                            read=self.config.read_timeout),
            retries=False,
            redirect=False,
        )

    def post_order(self, path: str, payload: Mapping, angel_headers: Mapping):
        """POST an Angel One order endpoint through Zero IP, without retries."""
        if path not in ALLOWED_ORDER_PATHS:
            raise ValueError("Only Angel One place/modify/cancel order paths are allowed.")
        if not isinstance(payload, Mapping):
            raise TypeError("Order payload must be a mapping.")
        if not isinstance(angel_headers, Mapping) or not angel_headers:
            raise ValueError("Angel One request headers are required.")

        # Guard against accidental proxy credential leakage into origin headers.
        headers = dict(angel_headers)
        forbidden = {"proxy-authorization", "x-snipy-proxy-ipv6"}
        if forbidden.intersection(str(k).lower() for k in headers):
            raise ValueError("Proxy credentials must not be supplied as origin headers.")
        headers["Content-Type"] = "application/json"

        import json
        body = json.dumps(dict(payload), separators=(",", ":"), allow_nan=False).encode("utf-8")
        return self._pool.request(
            "POST",
            ANGEL_V2_ORIGIN + path,
            body=body,
            headers=headers,
            timeout=Timeout(connect=self.config.connect_timeout,
                            read=self.config.read_timeout),
            retries=False,
            redirect=False,
        )


    def get_account_data(self, path: str, angel_headers: Mapping):
        """GET one allowlisted broker reconciliation endpoint; never retries."""
        if path not in ALLOWED_ACCOUNT_READ_PATHS:
            raise ValueError("Only allowlisted Angel One account-read paths are permitted.")
        if not isinstance(angel_headers, Mapping) or not angel_headers:
            raise ValueError("Angel One request headers are required.")
        headers = dict(angel_headers)
        forbidden = {"proxy-authorization", "x-snipy-proxy-ipv6"}
        if forbidden.intersection(str(key).lower() for key in headers):
            raise ValueError("Proxy credentials must not be supplied as origin headers.")
        headers["Content-Type"] = "application/json"
        return self._pool.request(
            "GET",
            ANGEL_V2_ORIGIN + path,
            headers=headers,
            timeout=Timeout(connect=self.config.connect_timeout,
                            read=self.config.read_timeout),
            retries=False,
            redirect=False,
        )
