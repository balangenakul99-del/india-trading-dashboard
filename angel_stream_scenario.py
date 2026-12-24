"""Angel One stream-backed F&O research panel; never submits orders."""
from __future__ import annotations


from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from backend.angel_feed_adapter import fresh_index_tick, fresh_option_rows, verified_contract_from_master
from backend.angel_stream import classify_tick_freshness
from backend.fno_engine import evaluate_fno_setup
from backend.nse_session import is_verified_fno_entry_window
from backend.account_snapshot import summarize_account_snapshot

IST = ZoneInfo("Asia/Kolkata")


def render_angel_stream_fno_research(load_data):
    """Render a separate stream-backed research workflow with fail-closed risk."""
    with st.expander("Angel One stream-backed F&O analysis · experimental", expanded=True):
        st.caption(
            "Uses Angel One exchange-timestamped index and subscribed NFO option ticks. "
            "Yahoo Finance supplies historical candles for technical context only. "
            "This panel is research-only: it does not place orders."
        )
        manager = st.session_state.get("angel_stream_manager")
        master = st.session_state.get("angel_master_df")
        if manager is None or master is None or master.empty:
            st.info(
                "First open Live F&O Execution, connect Angel One, load the contract master, refresh the read-only "
                "account snapshot, start the index WebSocket, and subscribe the CE/PE contracts you want to analyse."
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
                if not is_verified_fno_entry_window(now):
                    raise ValueError("NSE F&O new-entry window is closed or the holiday calendar is not verified.")
                account_snapshot = st.session_state.get("angel_account_snapshot")
                if not account_snapshot:
                    raise ValueError("Refresh the read-only Angel One account snapshot before analysing entries.")
                account_summary = summarize_account_snapshot(account_snapshot, now=now)
                available_cash = account_summary["available_cash"]
                if available_cash < 1000:
                    raise ValueError("Angel One available cash is below the ₹1,000 minimum strategy budget.")
                effective_budget = min(float(budget), 2000.0, available_cash / 1.05)
                if effective_budget < 1000:
                    raise ValueError("Available cash after the 5% reserve is below ₹1,000.")
                open_positions = len(account_summary["open_positions"])
                if account_summary["pending_orders"]:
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
                selected = result.get("selected_contract")
                proposal = None
                if str(result.get("decision", "")).startswith("BUY ") and isinstance(selected, dict):
                    contract = verified_contract_from_master(
                        master, selected["Option"], now=now,
                        master_loaded_at=st.session_state.get("angel_master_loaded_at"),
                    )
                    if str(selected.get("Token")) != contract["token"]:
                        raise ValueError("Research candidate token does not match the Angel One master.")
                    proposal = {
                        "created_at": now.isoformat(),
                        "source": "ANGEL_ONE_MASTER",
                        "contract": contract,
                        "side": "BUY",
                        "quantity": contract["lot_size"],
                        "limit_price": float(selected["Suggested limit"]),
                        "reference_ltp": float(selected["Entry LTP"]),
                        "exchange_timestamp": str(selected["Exchange timestamp"]),
                        "exchange_timestamp_verified": bool(selected.get("Exchange timestamp verified", False)),
                        "quote_time": str(selected["Quote time"]),
                        "budget": effective_budget,
                        "account_snapshot_at": account_snapshot["captured_at"],
                        "research_only": True,
                        "execution_ready": False,
                    }
                st.session_state["live_candidate_proposal"] = proposal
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
                st.session_state.pop("live_candidate_proposal", None)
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
            st.session_state.pop("live_candidate_proposal", None)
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
        snapshot_fresh = (
            index_freshness == "FRESH"
            and len(saved_option_rows) > 0
            and stale_option_count == 0
            and account_fresh
        )
        if not snapshot_fresh:
            # A proposal is actionable context only while every captured input remains fresh.
            st.session_state.pop("live_candidate_proposal", None)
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
        if snapshot_fresh:
            st.caption(
                "Account positions and pending orders were checked from a fresh Angel One snapshot. "
                "This is still research-only; no order is sent."
            )
        else:
            st.caption(
                "The captured account/market snapshot is stale or invalid. "
                "This result is research history only; no order is sent."
            )
