"""Durable coordinator for explicitly confirmed Angel One live orders.

This module does not run a strategy or a background worker. It records an
intent before broker submission and fails closed on ambiguous outcomes.
"""
from __future__ import annotations

from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

from backend.angel_order_api import (
    AngelOneOrderAPI,
    LiveOrderBlocked,
    OrderRejected,
    OrderSubmissionUncertain,
    build_nfo_limit_order,
)
from backend.execution_safety import ExecutionLedger
from backend.nse_session import is_verified_fno_session


class LiveExecutionCoordinator:
    """Persist one live order intent and submit it at most once."""

    def __init__(
        self, *, ledger: ExecutionLedger, order_api: AngelOneOrderAPI,
        account_api=None, session_verifier=is_verified_fno_session,
    ):
        self.ledger = ledger
        self.order_api = order_api
        self.account_api = account_api
        self.session_verifier = session_verifier

    def _verify_account_capacity(self, *, order_payload: dict) -> dict:
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        if not self.session_verifier(now):
            raise LiveOrderBlocked(
                "NSE F&O regular session is not verified; no live order was sent."
            )
        if self.account_api is None:
            raise LiveOrderBlocked("Verified Angel One account snapshots are required before live entry.")
        try:
            orders = self.account_api.get_order_book()
            positions = self.account_api.get_positions()
            rms = self.account_api.get_rms()
        except Exception as exc:
            raise LiveOrderBlocked("Angel One account preflight failed; no order was sent.") from exc
        if not isinstance(orders, list) or not isinstance(positions, list) or not isinstance(rms, dict):
            raise LiveOrderBlocked("Angel One account preflight returned invalid data.")

        terminal = {"complete", "completed", "filled", "cancelled", "canceled", "rejected"}
        for order in orders:
            if not isinstance(order, dict):
                raise LiveOrderBlocked("Angel One order book contains an invalid row.")
            if str(order.get("exchange", "")).upper() != "NFO":
                continue
            status = str(order.get("orderstatus") or order.get("status") or "").strip().lower()
            if status not in terminal:
                raise LiveOrderBlocked("An unresolved NFO broker order exists; reconcile it before entry.")

        for position in positions:
            if not isinstance(position, dict):
                raise LiveOrderBlocked("Angel One position snapshot contains an invalid row.")
            if str(position.get("exchange", "")).upper() != "NFO":
                continue
            try:
                net_quantity = float(position.get("netqty"))
            except (TypeError, ValueError, OverflowError) as exc:
                raise LiveOrderBlocked("An NFO position has an unknown net quantity.") from exc
            if not isfinite(net_quantity) or net_quantity != 0:
                raise LiveOrderBlocked("An existing NFO position is open; new entries are blocked.")

        try:
            available_cash = float(rms.get("availablecash"))
            estimated_outlay = float(order_payload["price"]) * int(order_payload["quantity"])
        except (TypeError, ValueError, OverflowError, KeyError) as exc:
            raise LiveOrderBlocked("Angel One RMS cash or order cost is missing/invalid.") from exc
        if not isfinite(available_cash) or available_cash < estimated_outlay * 1.05:
            raise LiveOrderBlocked("Available Angel One cash does not cover premium plus a 5% reserve.")

        timestamp = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")
        for snapshot_type, payload in (("orders", orders), ("positions", positions), ("rms", rms)):
            self.ledger.record_broker_observation(
                snapshot_type=snapshot_type,
                source_timestamp=timestamp,
                payload=payload,
                verified=True,
            )
        return {"available_cash": available_cash, "estimated_outlay": estimated_outlay}

    def reconcile_broker_state(self, *, account_api) -> dict:
        """Refresh read-only broker snapshots and reconcile known broker order IDs.

        Orders without a broker ID remain unresolved; this method deliberately
        does not guess-match or resubmit them.
        """
        order_book = account_api.get_order_book()
        trade_book = account_api.get_trade_book()
        positions = account_api.get_positions()
        rms = account_api.get_rms()
        if not all(isinstance(rows, list) for rows in (order_book, trade_book, positions)):
            raise ValueError("Broker account snapshots have an invalid list shape.")
        if not isinstance(rms, dict):
            raise ValueError("Broker RMS snapshot has an invalid shape.")

        timestamp = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")
        for snapshot_type, payload in (
            ("orders", order_book),
            ("trades", trade_book),
            ("positions", positions),
            ("rms", rms),
        ):
            self.ledger.record_broker_observation(
                snapshot_type=snapshot_type,
                source_timestamp=timestamp,
                payload=payload,
                verified=True,
            )

        orders_by_id = {
            str(row.get("orderid", "")).strip(): row
            for row in order_book
            if isinstance(row, dict) and str(row.get("orderid", "")).strip()
        }
        trades_by_order = {}
        for trade in trade_book:
            if isinstance(trade, dict):
                order_id = str(trade.get("orderid", "")).strip()
                if order_id:
                    trades_by_order.setdefault(order_id, []).append(trade)

        reconciled = []
        manual_review = []
        for intent in self.ledger.unresolved_orders():
            order_id = str(intent.get("broker_order_id") or "").strip()
            if not order_id:
                manual_review.append({
                    "intent_id": intent["id"],
                    "reason": "No broker order ID was persisted; do not guess-match.",
                })
                continue

            broker_order = orders_by_id.get(order_id)
            matching_trades = trades_by_order.get(order_id, [])
            if broker_order is None and not matching_trades:
                manual_review.append({
                    "intent_id": intent["id"],
                    "order_id": order_id,
                    "reason": "Order ID absent from current order and trade books.",
                })
                continue

            row = broker_order or {}
            status_text = str(row.get("orderstatus") or row.get("status") or "").strip().lower()
            filled = int(float(row.get("filledshares") or 0))
            if matching_trades:
                filled = max(filled, sum(int(float(t.get("fillsize") or 0)) for t in matching_trades))
            if status_text in {"complete", "completed", "filled"} or filled >= int(intent["quantity"]):
                target = "FILLED"
            elif status_text in {"cancelled", "canceled"}:
                target = "CANCELLED"
            elif status_text == "rejected":
                target = "REJECTED"
            elif filled > 0:
                target = "PARTIALLY_FILLED"
            else:
                target = "ACKNOWLEDGED"

            current = intent["state"]
            if current in {"SUBMITTING", "UNKNOWN"}:
                self.ledger.transition(
                    intent["id"], "ACKNOWLEDGED",
                    event_type="BROKER_ORDER_FOUND_DURING_RECONCILIATION",
                    broker_order_id=order_id,
                    detail={"order_status": status_text},
                )
                current = "ACKNOWLEDGED"
            if target != current:
                # Never regress a partial fill to a plain acknowledgement because
                # a broker snapshot may be slightly stale.
                if current in {"PARTIALLY_FILLED", "CANCEL_PENDING"} and target == "ACKNOWLEDGED":
                    target = current
                self.ledger.transition(
                    intent["id"], target,
                    event_type="BROKER_STATE_RECONCILED",
                    broker_order_id=order_id,
                    detail={
                        "order_status": status_text,
                        "filled_quantity": filled,
                        "trade_fills": len(matching_trades),
                    },
                )
            reconciled.append({
                "intent_id": intent["id"],
                "order_id": order_id,
                "state": target,
                "filled_quantity": filled,
            })

        return {
            "reconciled": reconciled,
            "manual_review": manual_review,
            "snapshot_timestamp": timestamp,
            "positions_count": len(positions),
            "rms_available_cash": rms.get("availablecash"),
        }

    def submit_confirmed_limit_buy(
        self,
        *,
        idempotency_key: str,
        contract: dict,
        price: float,
        budget: float,
        product_type: str = "INTRADAY",
        user_confirmed: bool = False,
    ) -> dict:
        if user_confirmed is not True:
            raise LiveOrderBlocked(
                "Explicit confirmation for this exact live order is required."
            )

        # Validate fully before recording or attempting any broker submission.
        payload = build_nfo_limit_order(
            contract=contract,
            side="BUY",
            price=price,
            budget=budget,
            product_type=product_type,
        )
        account_preflight = self._verify_account_capacity(order_payload=payload)
        intent = self.ledger.create_intent(
            idempotency_key=idempotency_key,
            mode="LIVE",
            instrument=payload["tradingsymbol"],
            side="BUY",
            quantity=int(payload["quantity"]),
            order_type="LIMIT",
            limit_price=float(payload["price"]),
            allow_live=True,
        )

        # A replay after a crash/timeout must never resubmit an unresolved order.
        if intent["state"] != "CREATED":
            raise LiveOrderBlocked(
                f"Intent {intent['id']} is already {intent['state']}; reconcile it first."
            )

        self.ledger.transition(
            intent["id"], "SUBMITTING", event_type="BROKER_SUBMISSION_STARTED",
            detail={"exchange": "NFO", "order_type": "LIMIT"},
        )
        try:
            result = self.order_api.place_limit_order(
                contract=contract,
                side="BUY",
                price=price,
                budget=budget,
                product_type=product_type,
                user_confirmed=True,
            )
        except OrderSubmissionUncertain as exc:
            self.ledger.transition(
                intent["id"], "UNKNOWN",
                event_type="BROKER_SUBMISSION_UNCERTAIN",
                last_error=str(exc)[:500],
            )
            raise
        except OrderRejected as exc:
            self.ledger.transition(
                intent["id"], "REJECTED",
                event_type="BROKER_ORDER_REJECTED",
                last_error=str(exc)[:500],
            )
            raise
        except LiveOrderBlocked as exc:
            self.ledger.transition(
                intent["id"], "REJECTED",
                event_type="LOCAL_EXECUTION_GATE_REJECTED",
                last_error=str(exc)[:500],
            )
            raise
        except Exception as exc:
            # A definite broker rejection is terminal. Unexpected failures are
            # conservatively UNKNOWN because the request may have crossed the wire.
            self.ledger.transition(
                intent["id"], "UNKNOWN",
                event_type="BROKER_RESPONSE_ERROR",
                last_error=str(exc)[:500],
            )
            raise

        order_id = str(result.get("order_id", "")).strip()
        if not order_id:
            self.ledger.transition(
                intent["id"], "UNKNOWN",
                event_type="BROKER_ACK_WITHOUT_ORDER_ID",
                last_error="Broker acknowledgement did not contain an order ID.",
            )
            raise OrderSubmissionUncertain(
                "Broker acknowledgement lacked an order ID; reconcile before retrying."
            )
        self.ledger.transition(
            intent["id"], "ACKNOWLEDGED",
            event_type="BROKER_ORDER_ACKNOWLEDGED",
            broker_order_id=order_id,
            detail={"broker_status": str(result.get("status", "SUBMITTED"))},
        )
        return {"intent_id": intent["id"], "account_preflight": account_preflight, **result}
