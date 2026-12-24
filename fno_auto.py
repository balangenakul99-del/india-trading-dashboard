"""Streamlit workspace for live Angel One F&O readiness and market monitoring."""
from datetime import datetime
import os
import platform
import socket
import uuid
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from backend.angel_credentials import (
    CredentialStoreUnavailable, delete_saved_credentials,
    load_saved_credentials, save_credentials, totp_now,
)
from backend.live_trading import live_trading_status
from backend.live_execution import LiveExecutionCoordinator
from backend.local_execution_store import open_local_execution_ledger
from backend.angel_account_api import AngelOneAccountAPI
from backend.account_snapshot import summarize_account_snapshot
from backend.angel_order_api import AngelOneSession
from backend.zeroip_proxy import ZeroIPConfig, ZeroIPOrderTransport

from backend.angel_stream import AngelOneStreamManager, classify_tick_freshness
from backend.exchange_candles import ExchangeCandleAggregator

IST = ZoneInfo("Asia/Kolkata")
INDEX_TOKENS = {"NIFTY": "99926000", "BANKNIFTY": "99926009"}


def _clear_angel_session():
    manager = st.session_state.get("angel_stream_manager")
    if manager is not None:
        manager.stop()
    st.session_state.pop("angel_stream_manager", None)
    for key in ("angel_jwt", "angel_feed", "angel_client", "angel_api",
                "angel_login_time", "angel_master_df", "auto_fno_master", "angel_account_snapshot",
                "zeroip_egress_verified", "live_candidate_proposal", "angel_stream_scenario_result",
                "angel_master_loaded_at", "local_execution_ledger_path",
                "local_execution_reconciliation"):
        st.session_state.pop(key, None)


def _cloud_credentials():
    try:
        secrets = st.secrets
        values = {
            "api_key": str(secrets.get("ANGEL_API_KEY", "")).strip(),
            "client_code": str(secrets.get("ANGEL_CLIENT_CODE", "")).strip(),
            "mpin": str(secrets.get("ANGEL_MPIN", "")).strip(),
            "totp_secret": str(secrets.get("ANGEL_TOTP_SECRET", "")).strip(),
        }
        return values if all(values.values()) else None
    except Exception:
        return None

def _establish_session(angel_login, credentials):
    code = totp_now(credentials["totp_secret"])
    session = angel_login(credentials["api_key"], credentials["client_code"], credentials["mpin"], code)
    st.session_state["angel_jwt"] = session["jwtToken"]
    st.session_state["angel_feed"] = session.get("feedToken", "")
    st.session_state["angel_client"] = credentials["client_code"]
    st.session_state["angel_api"] = credentials["api_key"]
    st.session_state["angel_login_time"] = datetime.now(IST).isoformat()

def _build_account_api():
    """Build read-only Angel One account access through the configured Zero IP route."""
    api_key = str(st.session_state.get("angel_api", "")).strip()
    client_code = str(st.session_state.get("angel_client", "")).strip()
    jwt = str(st.session_state.get("angel_jwt", "")).strip()
    if not all((api_key, client_code, jwt)):
        raise RuntimeError("Connect the Angel One session first.")
    try:
        config = ZeroIPConfig.from_streamlit_secrets(st.secrets)
    except Exception as exc:
        raise RuntimeError("Configure ZEROIP_PROXY_TOKEN and ZEROIP_IPV6 in Streamlit secrets.") from exc
    local_ip = str(st.secrets.get("ANGEL_CLIENT_LOCAL_IP", "")).strip()
    if not local_ip:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 1))
            local_ip = probe.getsockname()[0]
        finally:
            probe.close()
    mac = str(st.secrets.get("ANGEL_MAC_ADDRESS", "")).strip()
    if not mac:
        node = uuid.getnode()
        if node & (1 << 40):
            raise RuntimeError("Set ANGEL_MAC_ADDRESS in Streamlit secrets; this host did not expose a stable hardware MAC.")
        mac = ":".join(f"{(node >> shift) & 0xff:02x}" for shift in range(40, -1, -8))
    session = AngelOneSession(
        api_key=api_key, client_code=client_code, jwt_token=jwt,
        client_local_ip=local_ip, client_public_ip=config.ipv6_address,
        mac_address=mac,
    )
    transport = ZeroIPOrderTransport(config)
    return AngelOneAccountAPI(session=session, transport=transport), transport


def _refresh_account_snapshot():
    # Never let a failed refresh leave an older account snapshot eligible for readiness.
    st.session_state.pop("angel_account_snapshot", None)
    st.session_state["zeroip_egress_verified"] = False
    account_api, transport = _build_account_api()
    egress = transport.verify_egress_ipv6()
    if (
        not isinstance(egress, dict)
        or egress.get("matches_configured") is not True
    ):
        raise RuntimeError("Zero IP static IPv6 egress did not match the configured address.")
    snapshot = {
        "captured_at": datetime.now(IST).isoformat(),
        "orders": account_api.get_order_book(),
        "trades": account_api.get_trade_book(),
        "positions": account_api.get_positions(),
        "rms": account_api.get_rms(),
    }
    st.session_state["angel_account_snapshot"] = snapshot
    st.session_state["zeroip_egress_verified"] = True
    return snapshot


def _reconcile_account_to_local_ledger():
    """Read-only broker reconciliation into a per-user Windows SQLite ledger."""
    client_code = str(st.session_state.get("angel_client", "")).strip()
    if not client_code:
        raise RuntimeError("Angel One account identity is missing; local ledger cannot be scoped safely.")
    ledger = open_local_execution_ledger(client_code)
    account_api, transport = _build_account_api()
    egress = transport.verify_egress_ipv6()
    if not isinstance(egress, dict) or egress.get("matches_configured") is not True:
        raise RuntimeError("Static IPv6 egress verification failed; reconciliation was not trusted.")
    coordinator = LiveExecutionCoordinator(ledger=ledger, order_api=None, account_api=account_api)
    result = coordinator.reconcile_broker_state(account_api=account_api)
    observations = {
        name: ledger.latest_verified_observation(name)
        for name in ("orders", "trades", "positions", "rms")
    }
    if any(value is None for value in observations.values()):
        raise RuntimeError("The local ledger is missing one or more verified broker snapshots.")
    observation_times = [
        datetime.fromisoformat(str(observation["source_timestamp"]))
        for observation in observations.values()
    ]
    if any(value.tzinfo is None or value.utcoffset() is None for value in observation_times):
        raise RuntimeError("A broker observation timestamp is not timezone-aware.")
    captured_at = min(value.astimezone(IST) for value in observation_times)
    if (datetime.now(IST) - captured_at.astimezone(IST)).total_seconds() > 30:
        raise RuntimeError("Broker observations are stale; refresh the account before using this snapshot.")
    snapshot = {
        "captured_at": captured_at.astimezone(IST).isoformat(),
        "orders": observations["orders"]["payload"],
        "trades": observations["trades"]["payload"],
        "positions": observations["positions"]["payload"],
        "rms": observations["rms"]["payload"],
    }
    st.session_state["angel_account_snapshot"] = snapshot
    st.session_state["zeroip_egress_verified"] = True
    st.session_state["local_execution_ledger_path"] = ledger.path
    st.session_state["local_execution_reconciliation"] = result
    return ledger, result


def _connect_broker(angel_login):
    if st.session_state.get("angel_jwt"):
        return True
    cloud_credentials = _cloud_credentials()
    local_credentials = None
    store_message = ""
    if cloud_credentials is None:
        try:
            local_credentials = load_saved_credentials()
        except CredentialStoreUnavailable as exc:
            store_message = str(exc)
        except Exception:
            store_message = "Secure credential storage is unavailable on this host."
    saved = cloud_credentials or local_credentials
    if saved and not st.session_state.get("angel_auto_login_attempted"):
        st.session_state["angel_auto_login_attempted"] = True
        try:
            with st.spinner("Reconnecting to your linked Angel One account…"):
                _establish_session(angel_login, saved)
            st.rerun()
        except Exception as exc:
            st.error("Saved Angel One login failed (" + type(exc).__name__ + "). Re-enter credentials or check broker access.")
    with st.form("auto_fno_angel_login"):
        st.markdown("**Link Angel One account**")
        api_key = st.text_input("SmartAPI API key", type="password")
        client_code = st.text_input("Client code")
        mpin = st.text_input("MPIN", type="password")
        is_windows = platform.system() == "Windows"
        if is_windows:
            totp_secret = st.text_input("Authenticator setup key (Base32)", type="password", help="Required for automatic reconnection through Windows Credential Manager. This is not the rotating 6-digit code.")
            totp_code = st.text_input("Current 6-digit TOTP (one-time login)", max_chars=6, type="password")
            remember = st.checkbox("Remember securely on this Windows PC", value=False)
        else:
            totp_secret = ""
            totp_code = st.text_input("Current 6-digit TOTP", max_chars=6, type="password")
            remember = False
            st.caption("This app host cannot access your PC credential vault. For Streamlit Cloud, configure the four ANGEL_* values in App Settings > Secrets to reconnect automatically.")
        submitted = st.form_submit_button("Connect read-only feed", use_container_width=True)
    if submitted:
        if not all((api_key.strip(), client_code.strip(), mpin.strip())):
            st.error("Enter the API key, client code and MPIN.")
        elif remember and not totp_secret.strip():
            st.error("Enter your authenticator setup key to remember the account.")
        elif not remember and not (totp_code.strip().isdigit() and len(totp_code.strip()) == 6):
            st.error("Enter a current six-digit TOTP or choose secure remembering with the setup key.")
        else:
            credentials = {"api_key": api_key.strip(), "client_code": client_code.strip(), "mpin": mpin.strip(), "totp_secret": totp_secret.strip().replace(" ", "").upper()}
            try:
                code = totp_now(credentials["totp_secret"]) if remember else totp_code.strip()
                with st.spinner("Connecting to Angel One…"):
                    session = angel_login(credentials["api_key"], credentials["client_code"], credentials["mpin"], code)
                st.session_state["angel_jwt"] = session["jwtToken"]
                st.session_state["angel_feed"] = session.get("feedToken", "")
                st.session_state["angel_client"] = credentials["client_code"]
                st.session_state["angel_api"] = credentials["api_key"]
                st.session_state["angel_login_time"] = datetime.now(IST).isoformat()
                if remember:
                    try:
                        save_credentials(credentials)
                        st.success("Account linked in the operating-system credential vault.")
                    except CredentialStoreUnavailable as exc:
                        st.warning("Connected for this session, but secure remembering is unavailable: " + str(exc))
                st.rerun()
            except Exception as exc:
                st.error("Angel One connection failed: " + type(exc).__name__ + ". Check broker access and registered static-IP requirements.")
    if cloud_credentials is not None:
        st.caption("Deployment-managed Angel One secrets are configured; new sessions can reconnect automatically.")
    elif store_message:
        st.caption(store_message)
    st.caption("For Streamlit Cloud, configure ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_MPIN and ANGEL_TOTP_SECRET in App Settings > Secrets. The app cannot write Cloud Secrets itself.")
    return False

def _load_option_master(master_loader):
    cached = st.session_state.get("auto_fno_master")
    loaded_at = st.session_state.get("angel_master_loaded_at")
    if cached is not None and not cached.empty and loaded_at:
        try:
            age = (
                datetime.now(IST)
                - datetime.fromisoformat(loaded_at).astimezone(IST)
            ).total_seconds()
            if -2 <= age <= 24 * 60 * 60:
                return cached
        except (TypeError, ValueError):
            pass
    st.session_state.pop("auto_fno_master", None)
    raw = master_loader()
    required = {"name", "instrumenttype", "exch_seg", "symbol", "token",
                "expiry", "strike", "lotsize", "tick_size"}
    if raw is None or raw.empty or not required.issubset(raw.columns):
        raise ValueError("Angel One contract master is incomplete.")
    frame = raw[
        raw["exch_seg"].astype(str).str.upper().eq("NFO")
        & raw["instrumenttype"].astype(str).str.upper().eq("OPTIDX")
        & raw["name"].astype(str).str.upper().isin(["NIFTY", "BANKNIFTY"])
    ].copy()
    frame["expiry_dt"] = pd.to_datetime(frame["expiry"], format="%d%b%Y", errors="coerce")
    frame["strike_num"] = pd.to_numeric(frame["strike"], errors="coerce") / 100.0
    frame["lot_size"] = pd.to_numeric(frame["lotsize"], errors="coerce")
    frame = frame.dropna(subset=["expiry_dt", "strike_num", "lot_size"])
    frame = frame[frame["expiry_dt"].dt.date >= datetime.now(IST).date()]
    if frame.empty:
        raise ValueError("No unexpired NIFTY/BANKNIFTY index options were found.")
    st.session_state["auto_fno_master"] = frame
    st.session_state["angel_master_df"] = frame
    st.session_state["angel_master_loaded_at"] = datetime.now(IST).isoformat()
    return frame


def _start_or_extend_stream(manager, api_key, client_code, jwt, feed_token, underlying, token):
    index_group = [{"exchangeType": 1, "tokens": [INDEX_TOKENS[underlying]]}]
    if not manager.snapshot().get("thread_alive"):
        started = manager.start(
            api_key=api_key, client_code=client_code, jwt_token=jwt,
            feed_token=feed_token, token_groups=index_group,
        )
        return bool(started or manager.snapshot().get("thread_alive"))
    return bool(manager.subscribe(index_group))


def _subscribe_selected_contract(manager, underlying, token):
    snapshot = manager.snapshot()
    if not snapshot.get("thread_alive") or str(snapshot.get("status", "")).lower() != "connected":
        return False
    index_ok = manager.subscribe([{"exchangeType": 1, "tokens": [INDEX_TOKENS[underlying]]}])
    option_ok = manager.subscribe([{"exchangeType": 2, "tokens": [str(token)]}])
    return bool(index_ok and option_ok)


@st.fragment(run_every="15s")
def page_auto_fno(load_data, master_loader, quote_fetcher, angel_login,
                  stream_manager_class=AngelOneStreamManager):
    st.title("Live F&O Execution")
    st.caption("Search index options · monitor Angel One live data · verify live-execution readiness")
    st.warning("LIVE EXECUTION UNDER DEVELOPMENT · No real-money orders are sent by this build.")
    live_status = live_trading_status()
    with st.expander("Real-money trading · safety status", expanded=True):
        st.error("LIVE ORDER ROUTING LOCKED")
        st.write("The live execution foundation is being built. Order routing stays locked until broker, exchange, strategy and recovery checks pass.")
        for reason in live_status["blockers"]:
            st.write("• " + reason)
        st.caption("No broker order will be sent by this build.")
        st.markdown("**Snipy Zero IP diagnostics**")
        st.caption("Checks proxy CONNECT/TLS, Angel One v2 host reachability, and the IPv6 seen by an external IP-echo endpoint. No trading endpoint is called.")
        if st.button("Test Zero IP connection", key="zeroip_diagnostic"):
            try:
                zeroip_config = ZeroIPConfig.from_streamlit_secrets(st.secrets)
                zeroip_transport = ZeroIPOrderTransport(zeroip_config)
                with st.spinner("Testing Zero IP tunnel and IPv6 egress…"):
                    try:
                        angel_response = zeroip_transport.probe()
                    except Exception as exc:
                        detail = str(exc).replace(zeroip_config.bearer_token, "[redacted]").replace(zeroip_config.ipv6_address, "[redacted]")
                        st.error(f"Angel One v2 proxy CONNECT/TLS test failed: {type(exc).__name__}: {detail[:240]}")
                        st.stop()
                    st.write(f"Angel One v2 HTTPS response: HTTP {int(angel_response.status)}")
                    try:
                        egress = zeroip_transport.verify_egress_ipv6()
                    except Exception as exc:
                        detail = str(exc).replace(zeroip_config.bearer_token, "[redacted]").replace(zeroip_config.ipv6_address, "[redacted]")
                        st.error(f"IPv6 egress verification failed: {type(exc).__name__}: {detail[:240]}")
                        st.stop()
                if egress["matches_configured"]:
                    st.session_state["zeroip_egress_verified"] = True
                    st.success("Zero IP egress IPv6 matches the IPv6 configured in Streamlit secrets.")
                else:
                    st.session_state["zeroip_egress_verified"] = False
                    st.error("Zero IP egress IPv6 DOES NOT match the IPv6 configured in Streamlit secrets. Keep live trading disabled.")
                st.caption("The returned IP is checked internally and is not displayed. An HTTP response from Angel One confirms host reachability, not broker authentication.")
            except Exception as exc:
                st.error(f"Zero IP diagnostic failed: {type(exc).__name__}. Check Streamlit secrets and Snipy proxy settings. No order was sent.")

    if not _connect_broker(angel_login):
        return

    top_left, top_right = st.columns([4, 1])
    with top_left:
        st.success("Angel One session connected · market data only")
        st.caption(f"Session: {st.session_state.get('angel_login_time', 'active')}")
    with top_right:
        if st.button("Disconnect", use_container_width=True, key="auto_fno_disconnect"):
            _clear_angel_session()
            st.rerun()
        if platform.system() == "Windows" and _cloud_credentials() is None:
            if st.button("Forget linked credentials", use_container_width=True, key="auto_fno_forget"):
                try:
                    delete_saved_credentials(st.session_state.get("angel_client", ""))
                    _clear_angel_session()
                    st.session_state.pop("angel_auto_login_attempted", None)
                    st.success("Saved credentials removed from this PC.")
                    st.rerun()
                except CredentialStoreUnavailable as exc:
                    st.warning(str(exc))

    with st.expander("Read-only Angel One account check", expanded=False):
        st.caption("Refreshes order book, trade book, NFO positions and available cash. This does not place or modify orders.")
        if st.button("Refresh broker account snapshot", key="angel_account_refresh"):
            try:
                _refresh_account_snapshot()
                st.success("Angel One account snapshot refreshed.")
            except Exception as exc:
                st.session_state["zeroip_egress_verified"] = False
                st.error(f"Account check failed safely ({type(exc).__name__}): {exc}")
        st.divider()
        st.markdown("**Local execution audit ledger**")
        st.caption(
            "This read-only reconciliation stores Angel One order, trade, position and RMS snapshots "
            "in a SQLite database on this Windows PC. It does not place, modify or cancel orders."
        )
        local_store_available = platform.system() == "Windows" and bool(
            str(os.environ.get("LOCALAPPDATA", "")).strip()
        )
        if local_store_available:
            persist_consent = st.checkbox(
                "I agree to store these broker snapshots in a non-application-encrypted SQLite file on this PC.",
                key="local_execution_store_consent",
            )
            if st.button(
                "Reconcile broker account to local ledger",
                key="local_execution_reconcile",
                disabled=not persist_consent,
            ):
                try:
                    with st.spinner("Reading Angel One order, trade, position and RMS snapshots…"):
                        ledger, reconciliation = _reconcile_account_to_local_ledger()
                    st.success("Read-only reconciliation saved to the local execution ledger. No order action was sent.")
                    st.caption(f"Local database: {ledger.path}")
                    st.write(
                        f"Reconciled intents: {len(reconciliation['reconciled'])} · "
                        f"Manual review required: {len(reconciliation['manual_review'])} · "
                        f"Unresolved local intents: {len(ledger.unresolved_orders())}"
                    )
                    if reconciliation["manual_review"]:
                        st.warning("Some existing ledger entries require manual broker reconciliation.")
                        st.dataframe(pd.DataFrame(reconciliation["manual_review"]), use_container_width=True, hide_index=True)
                except Exception as exc:
                    st.error(f"Local reconciliation failed safely ({type(exc).__name__}): {exc}")
        else:
            st.info(
                "Local persistent execution storage is available only when this app is running "
                "directly on Windows with LOCALAPPDATA. It is disabled on Streamlit Cloud and other hosted runtimes."
            )

        account_snapshot = st.session_state.get("angel_account_snapshot")
        if account_snapshot:
            try:
                summary = summarize_account_snapshot(account_snapshot, now=datetime.now(IST))
                positions = summary["open_positions"]
                pending = summary["pending_orders"]
                c1, c2, c3 = st.columns(3)
                c1.metric("Available cash", f"₹{summary['available_cash']:,.2f}")
                c2.metric("Open NFO positions", len(positions))
                c3.metric("Pending NFO orders", len(pending))
                st.caption(f"Broker snapshot age: {summary['age_seconds']:.1f}s · captured {summary['captured_at']}")
                if positions:
                    st.dataframe(pd.DataFrame(positions), use_container_width=True, hide_index=True)
                if pending:
                    st.dataframe(pd.DataFrame(pending), use_container_width=True, hide_index=True)
            except Exception as exc:
                st.error(f"Stored broker snapshot is invalid ({type(exc).__name__}). Refresh it.")

    try:
        master = _load_option_master(master_loader)
    except Exception as exc:
        st.error(f"Contract search unavailable: {type(exc).__name__}: {exc}")
        return

    query = st.text_input(
        "Search F&O option",
        placeholder="Type NIFTY, BANKNIFTY or a contract symbol",
        key="auto_fno_search",
    ).strip().upper()
    matches = master.copy()
    if query:
        matches = matches[
            matches["symbol"].astype(str).str.upper().str.contains(query, regex=False)
            | matches["name"].astype(str).str.upper().str.contains(query, regex=False)
        ]
    else:
        matches = matches[matches["name"].astype(str).str.upper().eq("NIFTY")]

    if matches.empty:
        st.info("No matching unexpired index-option contracts. Try NIFTY or BANKNIFTY.")
        return

    available_underlyings = sorted(matches["name"].dropna().astype(str).str.upper().unique().tolist())
    underlying = st.selectbox(
        "Underlying",
        available_underlyings,
        index=available_underlyings.index("NIFTY") if "NIFTY" in available_underlyings else 0,
        key="auto_fno_underlying",
    )
    nearest_expiry = matches[matches["name"].astype(str).str.upper().eq(underlying)]["expiry_dt"].min()
    matches = matches[
        matches["name"].astype(str).str.upper().eq(underlying)
        & matches["expiry_dt"].eq(nearest_expiry)
    ].copy()
    matches = matches.sort_values(["strike_num", "symbol"])
    symbols = matches["symbol"].astype(str).tolist()
    selected_symbol = st.selectbox("Select contract", symbols, key="auto_fno_contract")
    selected = matches[matches["symbol"].astype(str).eq(selected_symbol)].iloc[0]
    underlying = str(selected["name"]).upper()
    token = str(selected["token"]).strip()
    lot_size = int(float(selected["lot_size"]))
    option_type = selected_symbol[-2:]

    c1, c2, c3 = st.columns(3)
    c1.metric("Underlying", underlying)
    c2.metric("Selected contract", selected_symbol)
    c3.metric("Verified lot size", f"{lot_size:,}")
    st.caption(f"Expiry {selected['expiry']} · Strike ₹{float(selected['strike_num']):,.0f} · {option_type}")

    manager = st.session_state.get("angel_stream_manager")
    if manager is None:
        manager = stream_manager_class()
        st.session_state["angel_stream_manager"] = manager

    s1, s2 = st.columns([1, 1])
    with s1:
        if st.button("Start / refresh market feed", type="secondary", use_container_width=True):
            try:
                ok = _start_or_extend_stream(
                    manager, st.session_state["angel_api"], st.session_state["angel_client"],
                    st.session_state["angel_jwt"], st.session_state.get("angel_feed", ""),
                    underlying, token,
                )
                if ok:
                    st.success("Index stream started. The selected option will subscribe automatically when connected.")
                else:
                    st.warning("Stream did not accept the subscription. Check the connection and retry.")
            except Exception as exc:
                st.error(f"Stream start failed: {type(exc).__name__}.")
    with s2:
        if st.button("Stop market feed", use_container_width=True):
            manager.stop()
            st.info("WebSocket stopped. Live execution readiness is blocked until the exchange feed is restored.")

    stream = manager.snapshot()
    if stream.get("thread_alive") and str(stream.get("status", "")).lower() == "connected":
        try:
            _subscribe_selected_contract(manager, underlying, token)
            stream = manager.snapshot()
        except Exception:
            pass
    st.caption(f"Market feed: {str(stream.get('status', 'disconnected')).upper()} · session-scoped")
    ticks = stream.get("ticks", [])
    relevant = [
        tick for tick in ticks
        if (str(tick.get("instrument_token")) == INDEX_TOKENS[underlying]
            and int(tick.get("exchange_type", 0)) == 1)
        or (str(tick.get("instrument_token")) == token
            and int(tick.get("exchange_type", 0)) == 2)
    ]
    if relevant:
        labels = {
            (1, INDEX_TOKENS[underlying]): underlying,
            (2, token): selected_symbol,
        }
        rows = []
        for tick in relevant:
            freshness, age = classify_tick_freshness(tick)
            key = (int(tick.get("exchange_type", 0)), str(tick.get("instrument_token", "")))
            rows.append({
                "Instrument": labels.get(key, str(tick.get("instrument_token", ""))),
                "LTP (₹)": float(tick.get("ltp", 0)),
                "Freshness": freshness,
                "Age": f"{age:.1f}s" if age is not None else "Invalid timestamp",
                "Exchange time (IST)": tick.get("exchange_timestamp", "—"),
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    else:
        st.info("Waiting for exchange-timestamped index and selected-option ticks.")

    # Display-only exchange-time candles. They are not passed into a live strategy
    # until session/calendar and full signal validation exist.
    index_token = INDEX_TOKENS[underlying]
    history = manager.tick_history(1, index_token)
    candle_builder = ExchangeCandleAggregator()
    for tick in history:
        try:
            received_at = datetime.fromisoformat(str(tick["received_at"]))
            candle_builder.add_tick(tick, now=received_at)
        except (KeyError, TypeError, ValueError):
            continue
    live_bars = candle_builder.completed_bars(1, index_token)
    st.markdown("**Angel One exchange-time 5-minute chart**")
    if not live_bars.empty:
        st.line_chart(live_bars[["Close"]].tail(60), height=230)
        st.caption(
            f"{len(live_bars)} completed candles · exchange timestamps · "
            "current unfinished candle excluded · display only"
        )
        st.dataframe(live_bars.tail(8), use_container_width=True)
    else:
        st.info("Collecting enough live ticks to complete the first 5-minute candle.")

    st.divider()
    st.subheader("Live execution readiness")
    st.error("REAL-MONEY ORDER ROUTING: LOCKED")
    session_ok = bool(st.session_state.get("angel_jwt"))
    stream_ok = bool(
        stream.get("thread_alive")
        and str(stream.get("status", "")).lower() == "connected"
    )
    from backend.nse_session import is_verified_fno_entry_window, is_verified_fno_session
    exchange_now = datetime.now(IST)
    exchange_session_ok = is_verified_fno_session(exchange_now)
    entry_window_ok = is_verified_fno_entry_window(exchange_now)
    static_ip_ok = bool(st.session_state.get("zeroip_egress_verified", False))
    account_snapshot = st.session_state.get("angel_account_snapshot")
    account_fresh = False
    account_flat = False
    no_pending_orders = False
    cash_ready = False
    if account_snapshot:
        try:
            summary = summarize_account_snapshot(account_snapshot, now=datetime.now(IST))
            account_fresh = True
            account_flat = not summary["open_positions"]
            no_pending_orders = not summary["pending_orders"]
            cash_ready = summary["available_cash"] >= 1000
        except Exception:
            account_fresh = account_flat = no_pending_orders = cash_ready = False
    readiness = [
        ("Angel One authenticated session", session_ok),
        ("Angel One WebSocket connected", stream_ok),
        ("Selected option contract found in Angel One master", bool(token and selected_symbol)),
        ("NSE F&O regular session and supported holiday calendar", exchange_session_ok),
        ("New-entry cutoff before 15:15 IST", entry_window_ok),
        ("Zero IP static IPv6 diagnostic passed this session", static_ip_ok),
        ("Fresh Angel One order/position/RMS snapshot", account_fresh),
        ("No existing NFO position", account_flat),
        ("No pending NFO broker order", no_pending_orders),
        ("Available Angel One cash at least ₹1,000", cash_ready),
    ]
    for label, passed in readiness:
        st.write(("✓ " if passed else "○ ") + label)
    proposal = st.session_state.get("live_candidate_proposal")
    st.markdown("**Supervised order preview · non-executable**")
    if proposal:
        contract = proposal.get("contract", {})
        try:
            quote_stamp = datetime.fromisoformat(str(proposal["exchange_timestamp"]))
            master_stamp = datetime.fromisoformat(str(contract["master_loaded_at"]))
            account_stamp = datetime.fromisoformat(str(proposal["account_snapshot_at"]))
            created_stamp = datetime.fromisoformat(str(proposal["created_at"]))
            now = datetime.now(IST)
            if any(stamp.tzinfo is None for stamp in (quote_stamp, master_stamp, account_stamp, created_stamp)):
                raise ValueError("A preview timestamp has no timezone.")
            quote_age = (now - quote_stamp.astimezone(IST)).total_seconds()
            master_age = (now - master_stamp.astimezone(IST)).total_seconds()
            account_age = (now - account_stamp.astimezone(IST)).total_seconds()
            proposal_age = (now - created_stamp.astimezone(IST)).total_seconds()
            quantity = int(proposal["quantity"])
            limit_price = float(proposal["limit_price"])
            reference_ltp = float(proposal["reference_ltp"])
            estimated_outlay = quantity * limit_price
            budget = float(proposal["budget"])
            lot_size = int(contract["lot_size"])
            tick_size = float(contract["tick_size"])
            tick_aligned = (
                tick_size > 0
                and abs(limit_price / tick_size - round(limit_price / tick_size)) <= 1e-7
            )
            preview_fresh = (
                proposal.get("source") == "ANGEL_ONE_MASTER"
                and contract.get("source") == "ANGEL_ONE_MASTER"
                and str(contract.get("token", "")).isdigit()
                and proposal.get("side") == "BUY"
                and proposal.get("exchange_timestamp_verified") is True
                and -2 <= quote_age <= 30
                and -2 <= master_age <= 24 * 60 * 60
                and -2 <= account_age <= 30
                and -2 <= proposal_age <= 30
                and 0 < limit_price <= reference_ltp
                and estimated_outlay <= budget
                and lot_size > 0 and quantity > 0 and quantity % lot_size == 0
                and tick_aligned
            )
            p1, p2, p3 = st.columns(3)
            p1.metric("Contract", str(contract.get("symbol", "Unknown")))
            p2.metric("Quantity", f"{quantity:,} units")
            p3.metric("Estimated premium outlay", f"₹{estimated_outlay:,.2f}")
            p4, p5, p6 = st.columns(3)
            p4.metric("Reference option LTP", f"₹{reference_ltp:,.2f}")
            p5.metric("Proposed limit", f"₹{limit_price:,.2f}")
            p6.metric("Research budget", f"₹{budget:,.0f}")
            st.caption(
                f"Exchange quote age {quote_age:.1f}s · instrument master age {master_age:.0f}s · "
                f"account snapshot age {account_age:.1f}s · candidate age {proposal_age:.1f}s · "
                f"tick size ₹{float(contract.get('tick_size', 0)):.2f}."
            )
            if preview_fresh:
                st.success("Preview inputs are currently within their freshness and budget checks.")
            else:
                st.warning("Preview is stale or fails a price, exchange-timestamp or budget check. Re-run research.")
            st.warning(
                "For this long-option BUY, the maximum contractual loss is the full premium outlay "
                "before charges. No protective stop is configured; a stop-limit can also fail to fill "
                "in a fast market. This estimate excludes brokerage, taxes and slippage, and cannot be submitted."
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            st.warning(f"Candidate preview unavailable or invalid ({type(exc).__name__}). Re-run fresh research.")
        st.caption(
            f"Contract resolved from Angel One instrument master at {contract.get('master_verified_at', 'unknown')}. "
            "This preview has no order-submit control; live routing remains locked."
        )
    else:
        st.info("No current research candidate. Run fresh Angel One stream analysis to populate a preview.")
    st.caption(
        "A green readiness item is not permission to trade. The execution engine still needs "
        "a transaction-specific confirmation UI, verified protective-order lifecycle, full strategy "
        "integration, account-specific compliance checks and a supervised restart-safe worker. "
        "The local ledger currently supports read-only broker reconciliation only; no order button is exposed."
    )
    st.info(
        "Legacy simulation controls are removed from this workspace. Historical records are retained "
        "for audit; this page is being rebuilt for live broker execution."
    )
