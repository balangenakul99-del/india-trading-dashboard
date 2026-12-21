"""Guarded Angel One NFO order adapter.

New BUY entries and modifications require live routing enabled, the persistent
kill switch OFF and explicit confirmation. Position-closing SELLs, protective
SELL stops and explicit cancellation remain available with the entry kill
switch ON as risk-reducing actions. It never retries.
"""
from __future__ import annotations

import ipaddress
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo
from typing import Mapping

from backend.zeroip_proxy import ZeroIPOrderTransport

PLACE_ORDER_PATH = "/rest/secure/angelbroking/order/v1/placeOrder"
MODIFY_ORDER_PATH = "/rest/secure/angelbroking/order/v1/modifyOrder"
CANCEL_ORDER_PATH = "/rest/secure/angelbroking/order/v1/cancelOrder"


class LiveOrderBlocked(RuntimeError):
    """A local safety precondition prevented live broker submission."""


class OrderSubmissionUncertain(RuntimeError):
    """The broker submission outcome is ambiguous; reconcile before retrying."""


class OrderRejected(RuntimeError):
    """Angel One returned an explicit, parseable order rejection."""


@dataclass(frozen=True)
class AngelOneSession:
    api_key: str
    client_code: str
    jwt_token: str
    client_local_ip: str
    client_public_ip: str
    mac_address: str

    def headers(self) -> dict[str, str]:
        values = {
            "Authorization": f"Bearer {self.jwt_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": self.client_local_ip,
            "X-ClientPublicIP": self.client_public_ip,
            "X-MACAddress": self.mac_address,
            "X-PrivateKey": self.api_key,
        }
        if any(not str(value).strip() for value in values.values()):
            raise ValueError("Angel One session headers are incomplete.")
        for label, address in (("local", self.client_local_ip), ("public", self.client_public_ip)):
            try:
                ipaddress.ip_address(address)
            except ValueError as exc:
                raise ValueError(f"Angel One client {label} IP address is invalid.") from exc
        if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}", self.mac_address):
            raise ValueError("Angel One MAC address must contain six hexadecimal octets.")
        return values


def build_nfo_limit_order(
    *,
    contract: Mapping,
    side: str,
    price: float,
    budget: float | None = None,
    product_type: str = "INTRADAY",
    quantity: int | None = None,
) -> dict:
    """Build a long-option BUY or position-closing SELL LIMIT order."""
    side = str(side).strip().upper()
    if side not in {"BUY", "SELL"}:
        raise ValueError("Only BUY and SELL NFO option orders are supported.")
    if not isinstance(contract, Mapping):
        raise TypeError("A verified contract mapping is required.")

    symbol = str(contract.get("symbol", "")).strip().upper()
    token = str(contract.get("token", "")).strip()
    expiry = contract.get("expiry")
    lot_raw = contract.get("lot_size")
    tick_raw = contract.get("tick_size")
    if (not symbol.startswith(("NIFTY", "BANKNIFTY"))
            or not symbol.endswith(("CE", "PE")) or not token.isdigit()):
        raise ValueError("Only verified NIFTY/BANKNIFTY NFO index-option contracts are supported.")
    if not expiry:
        raise ValueError("Contract expiry is required.")
    try:
        expiry_date = (
            expiry if isinstance(expiry, date)
            else datetime.strptime(str(expiry).strip().upper(), "%d%b%Y").date()
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Contract expiry is invalid.") from exc
    if expiry_date < datetime.now(ZoneInfo("Asia/Kolkata")).date():
        raise ValueError("Expired option contracts cannot be traded.")
    try:
        lot_float = float(lot_raw)
        tick = float(tick_raw)
        limit_price = float(price)
        capital = None if budget is None else float(budget)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Price, budget, lot size and tick size must be numeric.") from exc
    if (not math.isfinite(lot_float) or lot_float <= 0 or not lot_float.is_integer()
            or not math.isfinite(tick) or tick <= 0
            or not math.isfinite(limit_price) or limit_price <= 0):
        raise ValueError("Invalid lot, tick or limit price.")
    lot_size = int(lot_float)
    requested_quantity = lot_size if quantity is None else quantity
    if isinstance(requested_quantity, bool) or not isinstance(requested_quantity, int) or requested_quantity <= 0 or requested_quantity % lot_size:
        raise ValueError("Order quantity must be a positive whole number of contract lots.")
    if side == "BUY":
        if requested_quantity != lot_size:
            raise ValueError("BUY-to-open is limited to one verified lot.")
        if capital is None or not math.isfinite(capital) or not 1000 <= capital <= 2000:
            raise ValueError("BUY budget must be ₹1,000–₹2,000.")
    steps = limit_price / tick
    if abs(steps - round(steps)) > 1e-7:
        raise ValueError("Limit price is not aligned to the contract tick size.")
    outlay = limit_price * requested_quantity
    if side == "BUY":
        deployment_cap = capital * 0.90
        if outlay > deployment_cap + 1e-8:
            raise ValueError(
                f"One-lot premium ₹{outlay:,.2f} exceeds the 90% budget cap ₹{deployment_cap:,.2f}."
            )
    product_type = str(product_type).strip().upper()
    if product_type not in {"INTRADAY", "CARRYFORWARD"}:
        raise ValueError("Unsupported NFO product type.")

    return {
        "variety": "NORMAL",
        "tradingsymbol": symbol,
        "symboltoken": token,
        "transactiontype": side,
        "exchange": "NFO",
        "ordertype": "LIMIT",
        "producttype": product_type,
        "duration": "DAY",
        "price": f"{limit_price:.2f}",
        "triggerprice": "0",
        "squareoff": "0",
        "stoploss": "0",
        "quantity": str(requested_quantity),
    }



def build_nfo_stoploss_sell_order(
    *,
    contract: Mapping,
    trigger_price: float,
    limit_price: float,
    quantity: int,
    reference_ltp: float,
    reference_quote_at: str,
    product_type: str = "INTRADAY",
) -> dict:
    """Build a broker-hosted NFO SELL stop-loss-limit order from a fresh quote."""
    if not isinstance(contract, Mapping):
        raise TypeError("A verified contract mapping is required.")
    symbol = str(contract.get("symbol", "")).strip().upper()
    token = str(contract.get("token", "")).strip()
    try:
        expiry = contract.get("expiry")
        expiry_date = expiry if isinstance(expiry, date) else datetime.strptime(
            str(expiry).strip().upper(), "%d%b%Y"
        ).date()
        lot_size = float(contract.get("lot_size"))
        tick = float(contract.get("tick_size"))
        trigger = float(trigger_price)
        limit = float(limit_price)
        reference = float(reference_ltp)
        quote_stamp = datetime.fromisoformat(str(reference_quote_at))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Stop-loss contract, expiry, lot, tick, quote and prices must be valid.") from exc
    if not symbol.startswith(("NIFTY", "BANKNIFTY")) or not symbol.endswith(("CE", "PE")) or not token.isdigit():
        raise ValueError("Only verified NIFTY/BANKNIFTY NFO index-option contracts are supported.")
    if expiry_date < datetime.now(ZoneInfo("Asia/Kolkata")).date():
        raise ValueError("Expired option contracts cannot be protected.")
    if not math.isfinite(lot_size) or lot_size <= 0 or not lot_size.is_integer():
        raise ValueError("Contract lot size is invalid.")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0 or quantity % int(lot_size):
        raise ValueError("Stop-loss quantity must be a positive whole number of contract lots.")
    if not math.isfinite(tick) or tick <= 0 or not all(math.isfinite(v) and v > 0 for v in (trigger, limit, reference)):
        raise ValueError("Stop-loss trigger, limit and reference quote must be positive and finite.")
    if quote_stamp.tzinfo is None:
        raise ValueError("Stop-loss reference quote timestamp must include a timezone.")
    quote_age = (datetime.now(ZoneInfo("Asia/Kolkata")) - quote_stamp.astimezone(ZoneInfo("Asia/Kolkata"))).total_seconds()
    if quote_age < -2 or quote_age > 10:
        raise ValueError("Stop-loss reference quote is stale or from the future.")
    if not limit < trigger < reference:
        raise ValueError("SELL stop-loss requires limit < trigger < the fresh option LTP.")
    if abs(trigger / tick - round(trigger / tick)) > 1e-7 or abs(limit / tick - round(limit / tick)) > 1e-7:
        raise ValueError("Stop-loss trigger and limit prices must align to the contract tick size.")
    product_type = str(product_type).strip().upper()
    if product_type not in {"INTRADAY", "CARRYFORWARD"}:
        raise ValueError("Unsupported NFO product type.")
    return {
        "variety": "STOPLOSS",
        "tradingsymbol": symbol,
        "symboltoken": token,
        "transactiontype": "SELL",
        "exchange": "NFO",
        "ordertype": "STOPLOSS_LIMIT",
        "producttype": product_type,
        "duration": "DAY",
        "price": f"{limit:.2f}",
        "triggerprice": f"{trigger:.2f}",
        "squareoff": "0",
        "stoploss": "0",
        "quantity": str(quantity),
    }


class AngelOneOrderAPI:
    """Small, no-retry order boundary. No strategy or background worker lives here."""

    def __init__(
        self,
        *,
        session: AngelOneSession,
        transport: ZeroIPOrderTransport,
        kill_switch,
        live_enabled: bool = False,
    ):
        self.session = session
        self.transport = transport
        self.kill_switch = kill_switch
        # Configuration/environment variables must never unlock live routing.
        # The application must pass an explicit release-gate boolean.
        self.live_enabled = live_enabled is True

    def _post_order_action(self, path: str, payload: dict) -> dict:
        try:
            headers = self.session.headers()
        except Exception as exc:
            raise LiveOrderBlocked("Angel One request identity headers are invalid; no order action was sent.") from exc
        try:
            egress = self.transport.verify_egress_ipv6()
        except Exception as exc:
            raise LiveOrderBlocked("Static IPv6 egress verification failed; no order action was sent.") from exc
        try:
            observed_ip = ipaddress.ip_address(str(egress.get("observed_ipv6", "")).strip())
            configured_ip = ipaddress.ip_address(self.session.client_public_ip)
        except (AttributeError, ValueError) as exc:
            raise LiveOrderBlocked("Observed Zero IP address is invalid; no order action was sent.") from exc
        if (
            not isinstance(egress, dict)
            or egress.get("matches_configured") is not True
            or observed_ip != configured_ip
            or observed_ip.version != 6
        ):
            raise LiveOrderBlocked(
                "Observed Zero IP egress does not match the Angel One public-IP header; no order action was sent."
            )
        is_buy = str(payload.get("transactiontype", "")).upper() == "BUY"
        try:
            if is_buy:
                # Hold the ledger's SQLite write lock from the final kill-switch
                # read through the broker POST. Activating the switch therefore
                # linearizes either before this POST (and blocks it) or after it.
                with self.kill_switch.buy_submission_guard() as allowed:
                    if not allowed:
                        raise LiveOrderBlocked(
                            "Persistent emergency kill switch became active before broker submission; no order was sent."
                        )
                    response = self.transport.post_order(path, dict(payload), headers)
            else:
                response = self.transport.post_order(path, dict(payload), headers)
        except LiveOrderBlocked:
            raise
        except Exception as exc:
            raise OrderSubmissionUncertain(
                "Angel One order action outcome is unknown. Reconcile the broker order book before retrying."
            ) from exc
        try:
            status_code = int(response.status)
            body = json.loads(response.data.decode("utf-8"))
        except (AttributeError, TypeError, ValueError, UnicodeDecodeError) as exc:
            raise OrderSubmissionUncertain(
                "Angel One response status/body was malformed after submission. "
                "Reconcile the broker order book before retrying."
            ) from exc
        if isinstance(body, dict) and body.get("status") is False:
            message = body.get("message", "No broker detail returned.")
            raise OrderRejected(f"Angel One rejected the order action: {str(message)[:240]}")
        if status_code != 200:
            raise OrderSubmissionUncertain(
                f"Angel One returned HTTP {status_code}; reconcile the broker order book."
            )
        if not isinstance(body, dict):
            raise OrderSubmissionUncertain(
                "Angel One returned an unexpected response shape. Reconcile before retrying."
            )
        if body.get("status") is not True:
            message = body.get("message", "No broker detail returned.")
            raise OrderRejected(f"Angel One rejected the order action: {str(message)[:240]}")
        data = body.get("data")
        if not isinstance(data, dict):
            raise OrderSubmissionUncertain(
                "Angel One acknowledgement data was malformed. Reconcile before retrying."
            )
        order_id = str(data.get("orderid", "")).strip()
        if not order_id:
            raise OrderSubmissionUncertain(
                "Broker response did not include an order ID. Reconcile before retrying."
            )
        return {
            "order_id": order_id,
            "unique_order_id": str(data.get("uniqueorderid", "")).strip(),
            "status": "SUBMITTED",
            "message": str(body.get("message", "")),
        }

    def place_limit_order(
        self, *, contract: Mapping, side: str, price: float,
        budget: float | None = None, quantity: int | None = None,
        product_type: str = "INTRADAY", user_confirmed: bool = False,
    ) -> dict:
        """Place one confirmed NFO LIMIT entry/exit; never retries."""
        if not self.live_enabled:
            raise LiveOrderBlocked("Live order routing is disabled in application configuration.")
        if str(side).strip().upper() == "BUY" and self.kill_switch.kill_switch_active():
            raise LiveOrderBlocked("Persistent emergency kill switch is ON for new BUY entries.")
        if user_confirmed is not True:
            raise LiveOrderBlocked("Transaction-specific user confirmation is required.")
        payload = build_nfo_limit_order(
            contract=contract, side=side, price=price, budget=budget,
            product_type=product_type, quantity=quantity,
        )
        return self._post_order_action(PLACE_ORDER_PATH, payload)

    def place_stoploss_limit_order(
        self, *, contract: Mapping, trigger_price: float, limit_price: float,
        quantity: int, reference_ltp: float, reference_quote_at: str,
        product_type: str = "INTRADAY", user_confirmed: bool = False,
    ) -> dict:
        """Place a confirmed broker-hosted NFO SELL stop-loss-limit order."""
        if not self.live_enabled:
            raise LiveOrderBlocked("Live order routing is disabled in application configuration.")
        if user_confirmed is not True:
            raise LiveOrderBlocked("Transaction-specific stop-loss confirmation is required.")
        payload = build_nfo_stoploss_sell_order(
            contract=contract, trigger_price=trigger_price,
            limit_price=limit_price, quantity=quantity,
            reference_ltp=reference_ltp,
            reference_quote_at=reference_quote_at,
            product_type=product_type,
        )
        return self._post_order_action(PLACE_ORDER_PATH, payload)

    def modify_limit_order(
        self, *, order_id: str, contract: Mapping, side: str, price: float,
        quantity: int, budget: float | None = None,
        product_type: str = "INTRADAY", user_confirmed: bool = False,
    ) -> dict:
        """Modify an open/pending NFO LIMIT order after explicit confirmation."""
        if not self.live_enabled:
            raise LiveOrderBlocked("Live order routing is disabled in application configuration.")
        if self.kill_switch.kill_switch_active():
            raise LiveOrderBlocked("Persistent emergency kill switch is ON.")
        if user_confirmed is not True:
            raise LiveOrderBlocked("Transaction-specific modification confirmation is required.")
        broker_id = str(order_id or "").strip()
        if not broker_id:
            raise ValueError("A broker order ID is required for modification.")
        payload = build_nfo_limit_order(
            contract=contract, side=side, price=price, budget=budget,
            product_type=product_type, quantity=quantity,
        )
        payload["orderid"] = broker_id
        return self._post_order_action(MODIFY_ORDER_PATH, payload)

    def cancel_order(self, *, order_id: str, variety: str = "NORMAL", user_confirmed: bool = False) -> dict:
        """Cancel an existing order with live routing enabled, even if entries are killed."""
        if not self.live_enabled:
            raise LiveOrderBlocked("Live order routing is disabled in application configuration.")
        if user_confirmed is not True:
            raise LiveOrderBlocked("Explicit confirmation is required to cancel this broker order.")
        broker_id = str(order_id or "").strip()
        if not broker_id:
            raise ValueError("A broker order ID is required for cancellation.")
        order_variety = str(variety).strip().upper()
        if order_variety not in {"NORMAL", "STOPLOSS"}:
            raise ValueError("Unsupported order variety for cancellation.")
        return self._post_order_action(
            CANCEL_ORDER_PATH, {"variety": order_variety, "orderid": broker_id}
        )
