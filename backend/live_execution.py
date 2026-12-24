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
    build_nfo_stoploss_sell_order,
)
from backend.execution_safety import ExecutionLedger
from backend.nse_session import is_verified_fno_entry_window, is_verified_fno_session
from backend.account_snapshot import summarize_account_snapshot


class LiveExecutionCoordinator:
    """Persist one live order intent and submit it at most once."""

    def __init__(
        self, *, ledger: ExecutionLedger, order_api: AngelOneOrderAPI,
        account_api=None, session_verifier=is_verified_fno_session,
        entry_window_verifier=is_verified_fno_entry_window,
    ):
        self.ledger = ledger
        self.order_api = order_api
        self.account_api = account_api
        self.session_verifier = session_verifier
        self.entry_window_verifier = entry_window_verifier

    def _validate_master_contract(self, contract: dict, *, require_fresh_candidate: bool = True) -> None:
        if not isinstance(contract, dict) or contract.get("source") != "ANGEL_ONE_MASTER":
            raise LiveOrderBlocked("Live orders require a contract resolved from the Angel One instrument master.")
        if not str(contract.get("token", "")).strip().isdigit():
            raise LiveOrderBlocked("Angel One master token is missing or invalid.")
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        try:
            loaded_at = datetime.fromisoformat(str(contract["master_loaded_at"]))
            verified_at = datetime.fromisoformat(str(contract["master_verified_at"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveOrderBlocked("Angel One contract-master timestamps are missing or invalid.") from exc
        if loaded_at.tzinfo is None or verified_at.tzinfo is None:
            raise LiveOrderBlocked("Angel One contract-master timestamps must be timezone-aware.")
        master_age = (now - loaded_at.astimezone(now.tzinfo)).total_seconds()
        candidate_age = (now - verified_at.astimezone(now.tzinfo)).total_seconds()
        if master_age < -2 or master_age > 24 * 60 * 60:
            raise LiveOrderBlocked("Angel One instrument master is stale; refresh it before trading.")
        if require_fresh_candidate and (candidate_age < -2 or candidate_age > 30):
            raise LiveOrderBlocked("Research candidate is stale; rerun analysis on fresh Angel One ticks.")

    def _verify_account_capacity(self, *, order_payload: dict) -> dict:
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        if not self.entry_window_verifier(now):
            raise LiveOrderBlocked(
                "NSE F&O new-entry window is closed; new BUY orders stop at 15:15 IST."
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
        if not all(isinstance(row, dict) for row in trade_book):
            raise ValueError("Broker trade book contains an invalid row.")
        snapshot_summary = summarize_account_snapshot(
            {
                "captured_at": timestamp,
                "orders": order_book,
                "trades": trade_book,
                "positions": positions,
                "rms": rms,
            },
            now=datetime.now(ZoneInfo("Asia/Kolkata")),
        )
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
            # The coordinator persists SUBMITTING before any network POST. A
            # CREATED intent therefore proves the process stopped before a
            # broker request began and can be safely abandoned on recovery.
            if intent["state"] == "CREATED":
                self.ledger.transition(
                    intent["id"], "REJECTED",
                    event_type="ABANDONED_BEFORE_BROKER_SUBMISSION",
                    detail={"reason": "Recovered CREATED intent; broker POST was never started."},
                )
                reconciled.append({
                    "intent_id": intent["id"],
                    "order_id": None,
                    "state": "REJECTED",
                    "reason": "Abandoned before broker submission.",
                })
                continue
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
            elif filled > 0:
                # A cancelled/rejected order may still have partial executions
                # and therefore leave a real open position to manage.
                target = "PARTIALLY_FILLED"
            elif status_text in {"cancel pending", "cancel_pending"}:
                target = "CANCEL_PENDING"
            elif status_text in {"cancelled", "canceled"}:
                target = "CANCELLED"
            elif status_text == "rejected":
                target = "REJECTED"
            elif status_text in {"open", "pending", "trigger pending", "put order req received"}:
                target = "ACKNOWLEDGED"
            else:
                manual_review.append({
                    "intent_id": intent["id"],
                    "order_id": order_id,
                    "reason": f"Unrecognized broker order status: {status_text or 'missing'}.",
                })
                continue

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
                if current == "PARTIALLY_FILLED" and target in {
                    "ACKNOWLEDGED", "CANCELLED", "REJECTED"
                }:
                    # A later snapshot that omits earlier fills must not erase
                    # a previously verified position-bearing partial fill.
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

        # A partially filled BUY represents a real position even if the
        # remainder was cancelled. Once a fresh broker snapshot proves that
        # the original order is terminal and the matching NFO net position is
        # zero, close that trade-lifecycle record so it cannot block future
        # entries forever.
        pending_by_symbol = {
            str(row.get("tradingsymbol", row.get("symbol", ""))).strip().upper()
            for row in snapshot_summary["pending_orders"]
            if isinstance(row, dict)
        }
        for intent in self.ledger.unresolved_orders():
            if intent["state"] != "PARTIALLY_FILLED" or intent["side"] != "BUY":
                continue
            order_id = str(intent.get("broker_order_id") or "").strip()
            broker_order = orders_by_id.get(order_id)
            if not broker_order:
                continue
            broker_status = str(
                broker_order.get("orderstatus") or broker_order.get("status") or ""
            ).strip().lower()
            if broker_status not in {"cancelled", "canceled", "rejected"}:
                continue
            symbol = str(intent["instrument"]).strip().upper()
            if symbol in pending_by_symbol:
                continue
            matching_positions = [
                row for row in positions
                if str(row.get("exchange", "")).upper() == "NFO"
                and str(row.get("tradingsymbol", row.get("symbol", ""))).strip().upper() == symbol
            ]
            # An omitted symbol is not proof of a flat position. Require an
            # explicit zero-net row from the broker before closing this record.
            if not matching_positions:
                continue
            try:
                net_quantity = sum(float(row.get("netqty") or 0) for row in matching_positions)
            except (TypeError, ValueError, OverflowError):
                continue
            if isfinite(net_quantity) and net_quantity == 0:
                self.ledger.transition(
                    intent["id"], "CLOSED",
                    event_type="POSITION_CLOSED_RECONCILED",
                    detail={"broker_order_status": broker_status, "net_quantity": net_quantity},
                )
                reconciled.append({
                    "intent_id": intent["id"],
                    "order_id": order_id,
                    "state": "CLOSED",
                    "filled_quantity": int(float(broker_order.get("filledshares") or 0)),
                })

        return {
            "reconciled": reconciled,
            "manual_review": manual_review,
            "snapshot_timestamp": timestamp,
            "positions_count": len(positions),
            "open_nfo_positions": len(snapshot_summary["open_positions"]),
            "pending_nfo_orders": len(snapshot_summary["pending_orders"]),
            "rms_available_cash": snapshot_summary["available_cash"],
        }

    def _verify_exit_capacity(self, *, contract: dict, quantity: int) -> dict:
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        if not self.session_verifier(now):
            raise LiveOrderBlocked(
                "NSE F&O regular session is not verified; no live exit order was sent."
            )
        if self.account_api is None:
            raise LiveOrderBlocked("Verified Angel One account snapshots are required before live exit.")
        try:
            orders = self.account_api.get_order_book()
            positions = self.account_api.get_positions()
            rms = self.account_api.get_rms()
        except Exception as exc:
            raise LiveOrderBlocked("Angel One exit preflight failed; no order was sent.") from exc
        if not isinstance(orders, list) or not isinstance(positions, list) or not isinstance(rms, dict):
            raise LiveOrderBlocked("Angel One exit preflight returned invalid data.")

        terminal = {"complete", "completed", "filled", "cancelled", "canceled", "rejected"}
        for order in orders:
            if not isinstance(order, dict):
                raise LiveOrderBlocked("Angel One order book contains an invalid row.")
            if str(order.get("exchange", "")).upper() == "NFO":
                status = str(order.get("orderstatus") or order.get("status") or "").strip().lower()
                if status not in terminal:
                    raise LiveOrderBlocked("An unresolved NFO broker order exists; reconcile it before exit.")

        symbol = str(contract.get("symbol", "")).strip().upper()
        matching_positions = [
            row for row in positions
            if isinstance(row, dict)
            and str(row.get("exchange", "")).upper() == "NFO"
            and str(row.get("tradingsymbol", row.get("symbol", ""))).strip().upper() == symbol
        ]
        if not matching_positions:
            raise LiveOrderBlocked("No matching open NFO position exists to close.")
        net_quantity = 0.0
        for row in matching_positions:
            try:
                net_quantity += float(row.get("netqty"))
            except (TypeError, ValueError, OverflowError) as exc:
                raise LiveOrderBlocked("The matching NFO position has an unknown net quantity.") from exc
        if not isfinite(net_quantity) or net_quantity <= 0 or quantity > net_quantity:
            raise LiveOrderBlocked("SELL quantity exceeds the verified long NFO position.")

        timestamp = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")
        for snapshot_type, payload in (("orders", orders), ("positions", positions), ("rms", rms)):
            self.ledger.record_broker_observation(
                snapshot_type=snapshot_type,
                source_timestamp=timestamp,
                payload=payload,
                verified=True,
            )
        return {"open_net_quantity": net_quantity, "sell_quantity": quantity}

    def _submit_intent(
        self, *, intent: dict, contract: dict, side: str, price: float,
        budget: float | None, quantity: int, product_type: str,
        account_preflight: dict,
        order_type: str = "LIMIT",
        trigger_price: float | None = None,
        reference_ltp: float | None = None,
        reference_quote_at: str | None = None,
    ) -> dict:
        self.ledger.transition(
            intent["id"], "SUBMITTING", event_type="BROKER_SUBMISSION_STARTED",
            detail={"exchange": "NFO", "order_type": order_type, "side": side, "trigger_price": trigger_price},
        )
        try:
            if order_type == "STOPLOSS_LIMIT":
                result = self.order_api.place_stoploss_limit_order(
                    contract=contract,
                    trigger_price=trigger_price,
                    limit_price=price,
                    quantity=quantity,
                    reference_ltp=reference_ltp,
                    reference_quote_at=reference_quote_at,
                    product_type=product_type,
                    user_confirmed=True,
                )
            else:
                result = self.order_api.place_limit_order(
                    contract=contract,
                    side=side,
                    price=price,
                    budget=budget,
                    quantity=quantity,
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
        except ValueError as exc:
            self.ledger.transition(
                intent["id"], "REJECTED",
                event_type="LOCAL_ORDER_VALIDATION_REJECTED",
                last_error=str(exc)[:500],
            )
            raise
        except Exception as exc:
            self.ledger.transition(
                intent["id"], "UNKNOWN",
                event_type="BROKER_RESPONSE_ERROR",
                last_error=str(exc)[:500],
            )
            raise

        if not isinstance(result, dict):
            self.ledger.transition(
                intent["id"], "UNKNOWN",
                event_type="BROKER_ACK_INVALID_SHAPE",
                last_error="Order adapter returned a non-dictionary response.",
            )
            raise OrderSubmissionUncertain(
                "Order adapter returned an invalid acknowledgement; reconcile before retrying."
            )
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
        return {
            "intent_id": intent["id"],
            "account_preflight": account_preflight,
            **result,
        }

    def modify_confirmed_limit_order(
        self, *, intent_id: int, contract: dict, price: float,
        quantity: int, budget: float | None = None,
        product_type: str = "INTRADAY", user_confirmed: bool = False,
    ) -> dict:
        """Modify a known open NFO LIMIT order, then reconcile the broker state."""
        if user_confirmed is not True:
            raise LiveOrderBlocked("Explicit confirmation is required to modify this exact order.")
        intent = next(
            (row for row in self.ledger.unresolved_orders() if int(row["id"]) == int(intent_id)),
            None,
        )
        if intent is None or intent["state"] not in {"ACKNOWLEDGED", "PARTIALLY_FILLED"}:
            raise LiveOrderBlocked("Only a known acknowledged/part-filled order can be modified.")
        if intent.get("order_type") != "LIMIT":
            raise LiveOrderBlocked("Only NORMAL LIMIT orders can be modified; cancel and replace protective orders explicitly.")
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        if intent["side"] == "BUY" and not self.entry_window_verifier(now):
            raise LiveOrderBlocked("BUY-order modifications are blocked after the 15:15 IST entry cutoff.")
        if not self.session_verifier(now):
            raise LiveOrderBlocked("Order modification requires a verified NSE F&O regular session.")
        order_id = str(intent.get("broker_order_id") or "").strip()
        if not order_id:
            raise LiveOrderBlocked("No broker order ID is available to modify.")
        self._validate_master_contract(contract, require_fresh_candidate=False)
        if str(contract.get("symbol", "")).strip().upper() != str(intent["instrument"]).upper():
            raise LiveOrderBlocked("The modification contract does not match the original order.")
        if intent["side"] not in {"BUY", "SELL"} or quantity > int(intent["quantity"]):
            raise LiveOrderBlocked("Order modification cannot increase the original position quantity.")
        if self.account_api is None:
            raise LiveOrderBlocked("Verified Angel One order-book access is required before modification.")
        try:
            orders = self.account_api.get_order_book()
        except Exception as exc:
            raise LiveOrderBlocked("Could not verify the broker order before modification.") from exc
        if not isinstance(orders, list):
            raise LiveOrderBlocked("Angel One order book returned an invalid response.")
        broker_order = next(
            (row for row in orders if isinstance(row, dict)
             and str(row.get("orderid", "")).strip() == order_id),
            None,
        )
        if broker_order is None:
            raise LiveOrderBlocked("Broker order is absent from the latest order book; reconcile manually.")
        status = str(broker_order.get("orderstatus") or broker_order.get("status") or "").strip().lower()
        if status not in {"open", "pending", "trigger pending", "put order req received"}:
            raise LiveOrderBlocked(f"Broker order is {status or 'unknown'} and cannot be modified.")
        try:
            filled = int(float(broker_order.get("filledshares") or 0))
        except (TypeError, ValueError, OverflowError) as exc:
            raise LiveOrderBlocked("Broker filled quantity is invalid; modification is blocked.") from exc
        if quantity < filled:
            raise LiveOrderBlocked("Modified quantity cannot be less than the already-filled quantity.")
        if intent["side"] == "SELL":
            try:
                positions = self.account_api.get_positions()
                net_quantity = sum(
                    float(row.get("netqty") or 0)
                    for row in positions
                    if isinstance(row, dict)
                    and str(row.get("exchange", "")).upper() == "NFO"
                    and str(row.get("tradingsymbol", row.get("symbol", ""))).strip().upper()
                    == str(contract["symbol"]).strip().upper()
                )
            except Exception as exc:
                raise LiveOrderBlocked("Could not verify the remaining long position for SELL modification.") from exc
            if not isfinite(net_quantity) or net_quantity < quantity - filled:
                raise LiveOrderBlocked("Modified SELL quantity exceeds the remaining verified long position.")

        # Validate the complete modified order locally before marking its
        # broker outcome unknown or sending a network request.
        build_nfo_limit_order(
            contract=contract,
            side=intent["side"],
            price=price,
            budget=budget,
            quantity=quantity,
            product_type=product_type,
        )
        rms = None
        if intent["side"] == "BUY":
            try:
                rms = self.account_api.get_rms()
                available_cash = float(rms.get("availablecash"))
            except Exception as exc:
                raise LiveOrderBlocked("Could not verify available cash for BUY-order modification.") from exc
            if not isinstance(rms, dict) or not isfinite(available_cash):
                raise LiveOrderBlocked("Angel One RMS cash snapshot is invalid.")
            if available_cash < float(price) * quantity * 1.05:
                raise LiveOrderBlocked("Modified BUY order exceeds available cash after the 5% reserve.")

        snapshot_time = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")
        self.ledger.record_broker_observation(
            snapshot_type="orders",
            source_timestamp=snapshot_time,
            payload=orders,
            verified=True,
        )
        if intent["side"] == "SELL":
            self.ledger.record_broker_observation(
                snapshot_type="positions",
                source_timestamp=snapshot_time,
                payload=positions,
                verified=True,
            )
        else:
            self.ledger.record_broker_observation(
                snapshot_type="rms",
                source_timestamp=snapshot_time,
                payload=rms,
                verified=True,
            )
        self.ledger.transition(
            intent_id, "UNKNOWN", event_type="BROKER_MODIFY_REQUEST_STARTED",
            broker_order_id=order_id,
            detail={"new_price": price, "new_quantity": quantity},
        )
        # The intent is UNKNOWN before transport: a lost response may mean the
        # broker applied the change. Only definite pre-send/rejection errors
        # restore the last broker-known state.
        try:
            result = self.order_api.modify_limit_order(
                order_id=order_id,
                contract=contract,
                side=intent["side"],
                price=price,
                quantity=quantity,
                budget=budget,
                product_type=product_type,
                user_confirmed=True,
            )
        except (LiveOrderBlocked, OrderRejected, ValueError) as exc:
            # These adapter errors are raised before transport sends a request
            # or represent an explicit broker rejection.
            # Restore the broker-known state; only transport/response ambiguity
            # should leave the order UNKNOWN.
            self.ledger.transition(
                intent_id, intent["state"],
                event_type="MODIFY_NOT_APPLIED",
                broker_order_id=order_id,
                last_error=str(exc)[:500],
            )
            raise
        reconciliation = self.reconcile_broker_state(account_api=self.account_api)
        return {
            "intent_id": intent_id,
            "modify_requested": True,
            **result,
            "reconciliation": reconciliation,
        }

    def cancel_confirmed_order(self, *, intent_id: int, user_confirmed: bool = False) -> dict:
        """Request cancellation for a known open order; reconcile before assuming it is cancelled."""
        if user_confirmed is not True:
            raise LiveOrderBlocked("Explicit confirmation is required to cancel this exact order.")
        intent = next(
            (row for row in self.ledger.unresolved_orders() if int(row["id"]) == int(intent_id)),
            None,
        )
        if intent is None or intent["state"] not in {"ACKNOWLEDGED", "PARTIALLY_FILLED"}:
            raise LiveOrderBlocked("Only a known acknowledged/part-filled order can be cancelled.")
        order_id = str(intent.get("broker_order_id") or "").strip()
        if not order_id:
            raise LiveOrderBlocked("No broker order ID is available to cancel.")
        if self.account_api is None:
            raise LiveOrderBlocked("Verified Angel One order-book access is required before cancellation.")
        try:
            orders = self.account_api.get_order_book()
        except Exception as exc:
            raise LiveOrderBlocked("Could not verify the broker order before cancellation.") from exc
        if not isinstance(orders, list):
            raise LiveOrderBlocked("Angel One order book returned an invalid response.")
        broker_order = next(
            (row for row in orders if isinstance(row, dict)
             and str(row.get("orderid", "")).strip() == order_id),
            None,
        )
        if broker_order is None:
            raise LiveOrderBlocked("Broker order is absent from the latest order book; reconcile manually.")
        status = str(broker_order.get("orderstatus") or broker_order.get("status") or "").strip().lower()
        if status not in {"open", "pending", "trigger pending", "put order req received"}:
            raise LiveOrderBlocked(
                f"Broker order status is {status or 'unknown'}; refresh order/trade books before cancellation."
            )
        timestamp = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")
        self.ledger.record_broker_observation(
            snapshot_type="orders", source_timestamp=timestamp,
            payload=orders, verified=True,
        )
        self.ledger.transition(
            intent_id, "CANCEL_PENDING", event_type="BROKER_CANCEL_REQUEST_STARTED",
            broker_order_id=order_id,
        )
        try:
            variety = "STOPLOSS" if intent.get("order_type") == "STOPLOSS_LIMIT" else "NORMAL"
            result = self.order_api.cancel_order(
                order_id=order_id, variety=variety, user_confirmed=True
            )
        except (LiveOrderBlocked, OrderRejected, ValueError) as exc:
            # A local block or explicit broker rejection means the original
            # order remains in its last broker-known state.
            self.ledger.transition(
                intent_id, intent["state"], event_type="CANCEL_NOT_APPLIED",
                broker_order_id=order_id, last_error=str(exc)[:500],
            )
            raise
        except Exception as exc:
            self.ledger.transition(
                intent_id, "UNKNOWN", event_type="BROKER_CANCEL_OUTCOME_UNCERTAIN",
                last_error=str(exc)[:500],
            )
            raise
        # A successful cancel response is an acknowledgement only. The broker
        # order book must confirm CANCELLED before the ledger marks it terminal.
        return {"intent_id": intent_id, "cancel_requested": True, **result}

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
        self._validate_master_contract(contract)
        payload = build_nfo_limit_order(
            contract=contract, side="BUY", price=price,
            budget=budget, product_type=product_type,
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
        if intent["state"] != "CREATED":
            raise LiveOrderBlocked(
                f"Intent {intent['id']} is already {intent['state']}; reconcile it first."
            )
        return self._submit_intent(
            intent=intent, contract=contract, side="BUY", price=price,
            budget=budget, quantity=int(payload["quantity"]),
            product_type=product_type, account_preflight=account_preflight,
        )

    def submit_confirmed_limit_sell(
        self,
        *,
        idempotency_key: str,
        contract: dict,
        price: float,
        quantity: int,
        product_type: str = "INTRADAY",
        user_confirmed: bool = False,
    ) -> dict:
        if user_confirmed is not True:
            raise LiveOrderBlocked(
                "Explicit confirmation for this exact live exit is required."
            )
        self._validate_master_contract(contract, require_fresh_candidate=False)
        payload = build_nfo_limit_order(
            contract=contract, side="SELL", price=price,
            quantity=quantity, product_type=product_type,
        )
        account_preflight = self._verify_exit_capacity(
            contract=contract, quantity=int(payload["quantity"])
        )
        intent = self.ledger.create_intent(
            idempotency_key=idempotency_key,
            mode="LIVE",
            instrument=payload["tradingsymbol"],
            side="SELL",
            quantity=int(payload["quantity"]),
            order_type="LIMIT",
            limit_price=float(payload["price"]),
            allow_live=True,
            allow_exit_from_partial_fill=True,
        )
        if intent["state"] != "CREATED":
            raise LiveOrderBlocked(
                f"Exit intent {intent['id']} is already {intent['state']}; reconcile it first."
            )
        return self._submit_intent(
            intent=intent, contract=contract, side="SELL", price=price,
            budget=None, quantity=int(payload["quantity"]),
            product_type=product_type, account_preflight=account_preflight,
        )

    def submit_confirmed_stoploss_sell(
        self,
        *,
        idempotency_key: str,
        contract: dict,
        trigger_price: float,
        limit_price: float,
        quantity: int,
        reference_ltp: float,
        reference_quote_at: str,
        product_type: str = "INTRADAY",
        user_confirmed: bool = False,
    ) -> dict:
        """Attach a broker-hosted stop-loss-limit SELL using a fresh option quote."""
        if user_confirmed is not True:
            raise LiveOrderBlocked("Explicit confirmation for this exact protective stop-loss is required.")
        self._validate_master_contract(contract, require_fresh_candidate=False)
        payload = build_nfo_stoploss_sell_order(
            contract=contract,
            trigger_price=trigger_price,
            limit_price=limit_price,
            quantity=quantity,
            reference_ltp=reference_ltp,
            reference_quote_at=reference_quote_at,
            product_type=product_type,
        )
        account_preflight = self._verify_exit_capacity(
            contract=contract, quantity=int(payload["quantity"])
        )
        intent = self.ledger.create_intent(
            idempotency_key=idempotency_key,
            mode="LIVE",
            instrument=payload["tradingsymbol"],
            side="SELL",
            quantity=int(payload["quantity"]),
            order_type="STOPLOSS_LIMIT",
            limit_price=float(payload["price"]),
            allow_live=True,
            allow_exit_from_partial_fill=True,
        )
        if intent["state"] != "CREATED":
            raise LiveOrderBlocked(
                f"Protective stop-loss intent {intent['id']} is already {intent['state']}; reconcile it first."
            )
        return self._submit_intent(
            intent=intent,
            contract=contract,
            side="SELL",
            price=limit_price,
            budget=None,
            quantity=int(payload["quantity"]),
            product_type=product_type,
            account_preflight=account_preflight,
            order_type="STOPLOSS_LIMIT",
            trigger_price=trigger_price,
            reference_ltp=reference_ltp,
            reference_quote_at=reference_quote_at,
        )

