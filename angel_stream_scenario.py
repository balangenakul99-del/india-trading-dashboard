"""Angel One stream-backed F&O research panel; never submits orders."""
from __future__ import annotations

import math

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from backend.angel_feed_adapter import fresh_index_tick, fresh_option_rows
from backend.angel_stream import classify_tick_freshness
from backend.fno_engine import evaluate_fno_setup
from backend.nse_session import is_verified_fno_session

IST = ZoneInfo("Asia/Kolkata")


def render_angel_stream_fno_research(load_data):
    """Render a separate stream-backed research workflow with fail-closed risk."""
    with st.expander("Angel One stream-backed F&O analysis · experimental", expanded=True):
        st.caption(
            "Uses Angel One exchange-timestamped index and subscribed NFO option ticks. "
            "Yahoo Finance supplies historical candles for technical context only. "
            "This panel is research-only: it does not place paper or live orders."
        )
        manager = st.session_state.get("angel_stream_manager")
        master = st.session_state.get("angel_master_df")
        if manager is None or master is None or master.empty:
            st.info(
                "First open Angel One SmartAPI, load the Angel One contract master, "
                "start the index WebSocket, and subscribe the CE/PE contracts you want to analyse."
            )
            return

        underlying = st.selectbox(
            "Angel One underlying", ["NIFTY", "BANKNIFTY"], key="angel_scenario_underlying"
        )
        option_master = master[
            master["name"].astype(str).str.upper().eq(underlying)
            & master["instrumenttype"].astype(str).str.upper().eq("OPTIDX")
            & master["exch_seg"].astype(str).str.upper().eq("NFO")
        ].copy()
        option_master["expiry_dt"] = pd.to_datetime(
            option_master["expiry"], format="%d%b%Y", errors="coerce"
        )
        today = datetime.now(IST).date()
        expiries = sorted(
            day for day in option_master["expiry_dt"].dropna().dt.date.unique().tolist()
            if day >= today
        )
        if not expiries:
            st.warning("No valid unexpired index-option expiries exist in the loaded Angel One master.")
            return
        expiry = st.selectbox("Angel One option expiry", expiries, key="angel_scenario_expiry")
        horizon = st.selectbox(
            "Forecast horizon", [6, 12, 18, 24], index=1,
            format_func=lambda value: f"{value * 5} minutes",
            key="angel_scenario_horizon",
        )
        budget = st.number_input(
            "Maximum premium budget (₹)", min_value=1000.0, max_value=2000.0,
            value=1500.0, step=50.0, key="angel_scenario_budget",
        )
        deploy = st.slider(
            "Maximum deployment (%)", min_value=10, max_value=90, value=90,
            step=5, key="angel_scenario_deploy",
        )

        snapshot = manager.snapshot()
        ticks = snapshot.get("ticks", [])
        st.caption(
            f"Angel One stream status: {snapshot.get('status', 'unknown')} · "
            f"cached ticks: {len(ticks)} · thread alive: {bool(snapshot.get('thread_alive'))}"
        )
        if st.button("Analyse fresh Angel One stream data", type="primary",
                     key="run_angel_stream_scenario"):
            try:
                if not snapshot.get("thread_alive") or str(snapshot.get("status", "")).lower() != "connected":
                    raise ValueError("Angel One WebSocket is not connected. Restart the stream and wait for its connected status.")
                now = datetime.now(IST)
                if not is_verified_fno_session(now):
                    raise ValueError("NSE F&O regular session/holiday calendar is not verified for this date and time.")
                account_snapshot = st.session_state.get("angel_account_snapshot")
                if not account_snapshot:
                    raise ValueError("Refresh the read-only Angel One account snapshot before analysing entries.")
                snapshot_time = datetime.fromisoformat(account_snapshot["captured_at"])
                snapshot_age = (now - snapshot_time.astimezone(IST)).total_seconds() if snapshot_time.tzinfo else float("inf")
                if snapshot_age < -2 or snapshot_age > 30:
                    raise ValueError("Angel One account snapshot is stale or from the future. Refresh order book, positions and RMS.")
                positions = account_snapshot.get("positions")
                orders = account_snapshot.get("orders")
                rms = account_snapshot.get("rms")
                if not isinstance(positions, list) or not isinstance(orders, list) or not isinstance(rms, dict):
                    raise ValueError("Angel One account snapshot is incomplete.")
                available_cash = float(rms.get("availablecash"))
                if not math.isfinite(available_cash) or available_cash < 1000:
                    raise ValueError("Angel One available cash is below the ₹1,000 minimum strategy budget.")
                effective_budget = min(float(budget), 2000.0, available_cash / 1.05)
                if effective_budget < 1000:
                    raise ValueError("Available cash after the 5% reserve is below ₹1,000.")
                open_positions = 0
                for position in positions:
                    if not isinstance(position, dict):
                        raise ValueError("Angel One position snapshot contains an invalid row.")
                    if str(position.get("exchange", "")).upper() == "NFO":
                        net_quantity = float(position.get("netqty") or 0)
                        if not math.isfinite(net_quantity):
                            raise ValueError("Angel One NFO position quantity is invalid.")
                        if net_quantity != 0:
                            open_positions += 1
                terminal = {"complete", "completed", "filled", "cancelled", "canceled", "rejected"}
                for order in orders:
                    if not isinstance(order, dict):
                        raise ValueError("Angel One order snapshot contains an invalid row.")
                    if str(order.get("exchange", "")).upper() == "NFO":
                        status = str(order.get("orderstatus") or order.get("status") or "").lower()
                        if status not in terminal:
                            raise ValueError("An NFO broker order is pending. Reconcile it before considering another entry.")
                index_tick = fresh_index_tick(ticks, underlying, now=now)
                option_rows, rejected = fresh_option_rows(
                    master, ticks, underlying, expiry, now=now
                )
                symbol = "^NSEI" if underlying == "NIFTY" else "^NSEBANK"
                with st.spinner("Loading historical candles and running the F&O research engine…"):
                    candles_5m = load_data(symbol, "5d", "5m")
                    candles_15m = load_data(symbol, "10d", "15m")
                    candles_60m = load_data(symbol, "1mo", "60m")
                    result = evaluate_fno_setup(
                        candles_5m=candles_5m,
                        candles_15m=candles_15m,
                        candles_60m=candles_60m,
                        option_rows=option_rows,
                        capital=effective_budget,
                        deployment_fraction=min(float(deploy) / 100.0, 0.90),
                        open_positions=open_positions,
                        quote_fetched_at=None,
                        exchange_timestamp_verified=True,
                        scenario_count=1000,
                        horizon_bars=int(horizon),
                        now=now,
                        spot_override=float(index_tick["ltp"]),
                    )
                st.session_state["angel_stream_scenario_result"] = {
                    "result": result,
                    "index_tick": index_tick,
                    "option_rows": option_rows,
                    "rejected": rejected,
                    "underlying": underlying,
                    "expiry": str(expiry),
                    "analysed_at": now.isoformat(),
                    "account_snapshot_at": account_snapshot["captured_at"],
                    "effective_budget": effective_budget,
                    "budget": float(budget),
                    "deployment_pct": int(deploy),
                    "horizon_bars": int(horizon),
                }
            except Exception as exc:
                st.session_state.pop("angel_stream_scenario_result", None)
                st.error(f"Angel One analysis stopped safely: {type(exc).__name__}: {exc}")

        saved = st.session_state.get("angel_stream_scenario_result")
        if (
            not saved
            or saved.get("underlying") != underlying
            or saved.get("expiry") != str(expiry)
            or saved.get("budget") != float(budget)
            or saved.get("deployment_pct") != int(deploy)
            or saved.get("horizon_bars") != int(horizon)
        ):
            st.info("Subscribe fresh CE/PE contracts in the Angel One page, then run the analysis.")
            return
        result = saved["result"]
        index_tick = saved["index_tick"]
        current_time = datetime.now(IST)
        index_freshness, index_age = classify_tick_freshness(index_tick, now=current_time)
        saved_option_rows = saved["option_rows"]
        stale_option_count = 0
        for _, option_row in saved_option_rows.iterrows():
            option_freshness, _ = classify_tick_freshness({
                "exchange_timestamp": option_row.get("exchange_timestamp")
            }, now=current_time)
            if option_freshness != "FRESH":
                stale_option_count += 1
        account_stamp = datetime.fromisoformat(saved["account_snapshot_at"])
        account_age = (current_time - account_stamp.astimezone(IST)).total_seconds()
        account_fresh = -2 <= account_age <= 30
        snapshot_fresh = index_freshness == "FRESH" and stale_option_count == 0 and account_fresh
        if not snapshot_fresh:
            st.warning(
                f"This analysis snapshot is no longer fully fresh: index={index_freshness}, "
                f"stale/invalid option quotes={stale_option_count}, broker account age={account_age:.1f}s. "
                "Refresh the Angel One account snapshot and receive new ticks before re-running."
            )
        else:
            st.success(
                f"Snapshot freshness check: index FRESH ({index_age:.1f}s); "
                f"all {len(saved_option_rows)} option quotes FRESH; broker account FRESH ({account_age:.1f}s)."
            )
        st.markdown("##### Verified market inputs")
        left, right = st.columns(2)
        left.metric(f"{underlying} exchange LTP", f"₹{float(index_tick['ltp']):,.2f}")
        right.metric("Fresh NFO option contracts", f"{len(saved['option_rows']):,}")
        st.caption(
            f"Index exchange timestamp: {index_tick['exchange_timestamp']} · "
            f"Analysis captured: {saved['analysed_at']}"
        )
        if saved["rejected"]:
            with st.expander("Option contracts excluded by freshness/specification checks"):
                st.write("\n".join(saved["rejected"][:30]))

        ranked = result.get("ranked_candidates")
        if not snapshot_fresh:
            st.info("Ranked candidates are hidden because the captured market snapshot is stale or invalid.")
        elif ranked is not None and not ranked.empty:
            cols = [
                "Option", "Token", "Entry LTP", "Expiry", "Lot size",
                "Capital required", "Profit probability", "Expected return",
                "Exchange timestamp", "Exchange timestamp verified",
            ]
            st.dataframe(ranked[[column for column in cols if column in ranked.columns]],
                         use_container_width=True, hide_index=True)
        st.markdown("##### Central F&O engine decision")
        st.warning("NO TRADE unless every independent account, session and risk gate passes.")
        for reason in result.get("reasons", []):
            st.write("• " + str(reason))
        st.caption(
            "Account positions and pending orders were checked from a fresh Angel One snapshot. "
            "This is still research-only; no order is sent."
        )
