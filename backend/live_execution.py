"""Durable coordinator for explicitly confirmed Angel One live orders.

This module does not run a strategy or a background worker. It records an
intent before broker submission and fails closed on ambiguous outcomes.
"""
from __future__ import annotations

from backend.angel_order_api import (
    AngelOneOrderAPI,
    LiveOrderBlocked,
    OrderRejected,
    OrderSubmissionUncertain,
    build_nfo_limit_order,
)
from backend.execution_safety import ExecutionLedger


class LiveExecutionCoordinator:
    """Persist one live order intent and submit it at most once."""

    def __init__(self, *, ledger: ExecutionLedger, order_api: AngelOneOrderAPI):
        self.ledger = ledger
        self.order_api = order_api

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
        return {"intent_id": intent["id"], **result}
