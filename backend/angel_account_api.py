"""Read-only Angel One account snapshots used for order reconciliation."""
from __future__ import annotations

import json

from backend.zeroip_proxy import ALLOWED_ACCOUNT_READ_PATHS, ZeroIPOrderTransport


ORDER_BOOK_PATH = "/rest/secure/angelbroking/order/v1/getOrderBook"
TRADE_BOOK_PATH = "/rest/secure/angelbroking/order/v1/getTradeBook"
POSITION_PATH = "/rest/secure/angelbroking/order/v1/getPosition"
RMS_PATH = "/rest/secure/angelbroking/user/v1/getRMS"


class AccountSnapshotError(RuntimeError):
    """An account snapshot could not be trusted."""


class AngelOneAccountAPI:
    """Fetch broker snapshots; this class has no order-placement methods."""

    def __init__(self, *, session, transport: ZeroIPOrderTransport):
        self.session = session
        self.transport = transport

    def _get(self, path: str):
        if path not in ALLOWED_ACCOUNT_READ_PATHS:
            raise ValueError("Unsupported Angel One account snapshot.")
        try:
            response = self.transport.get_account_data(path, self.session.headers())
            if int(getattr(response, "status", 0)) != 200:
                raise AccountSnapshotError(
                    f"Angel One account endpoint returned HTTP {getattr(response, 'status', 'unknown')}."
                )
            body = json.loads(response.data.decode("utf-8"))
        except AccountSnapshotError:
            raise
        except Exception as exc:
            raise AccountSnapshotError(
                "Angel One account snapshot failed; do not infer a zero balance or flat position."
            ) from exc
        if not isinstance(body, dict) or body.get("status") is not True:
            message = body.get("message", "Invalid broker response.") if isinstance(body, dict) else "Invalid broker response."
            raise AccountSnapshotError(str(message)[:240])
        data = body.get("data")
        if path in {ORDER_BOOK_PATH, TRADE_BOOK_PATH, POSITION_PATH}:
            if data is None:
                data = []
            if not isinstance(data, list):
                raise AccountSnapshotError("Angel One returned an unexpected account-list shape.")
        if path == RMS_PATH and not isinstance(data, dict):
            raise AccountSnapshotError("Angel One returned an unexpected RMS response shape.")
        return data

    def get_order_book(self) -> list[dict]:
        return self._get(ORDER_BOOK_PATH)

    def get_trade_book(self) -> list[dict]:
        return self._get(TRADE_BOOK_PATH)

    def get_positions(self) -> list[dict]:
        return self._get(POSITION_PATH)

    def get_rms(self) -> dict:
        return self._get(RMS_PATH)
