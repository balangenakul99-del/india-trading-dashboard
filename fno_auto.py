"""Minimal Streamlit surface for the backend-owned automatic F&O paper engine."""
from datetime import datetime
import platform
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from backend.angel_credentials import (
    CredentialStoreUnavailable, delete_saved_credentials,
    load_saved_credentials, save_credentials, totp_now,
)
from backend.live_trading import live_trading_status
from backend.zeroip_proxy import ZeroIPConfig, ZeroIPOrderTransport

from backend.auto_fno import (
    get_auto_paper_dashboard,
    get_config,
    run_auto_paper_cycle,
    set_auto_paper_enabled,
)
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
                "angel_login_time", "angel_master_df", "auto_fno_master"):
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
    if cached is not None and not cached.empty:
        return cached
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
    st.title("Automatic F&O")
    st.caption("Search one index option · arm automatic paper mode · monitor the engine")
    st.warning("PAPER TRADING ONLY · No broker order, modify, cancel or GTT endpoint is present.")
    live_status = live_trading_status()
    with st.expander("Real-money trading · safety status", expanded=True):
        st.error("LIVE ORDER ROUTING LOCKED")
        st.write("Real-money execution is not enabled. Verified market-data and account-safety gates are incomplete.")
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
                    st.success("Zero IP egress IPv6 matches the IPv6 configured in Streamlit secrets.")
                else:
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
            account = get_auto_paper_dashboard()
            if account["open_positions"]:
                st.warning("Disconnect is blocked while a paper position is open. Keep market-data access available so the backend can continue checking simulated exits.")
            else:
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
            st.info("WebSocket stopped. New entries remain blocked; open paper positions still use fresh quote checks when available.")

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
        tick_cols = st.columns(len(relevant))
        for col, tick in zip(tick_cols, relevant):
            freshness, age = classify_tick_freshness(tick)
            col.metric(str(tick.get("instrument_token")), f"₹{float(tick.get('ltp', 0)):,.2f}")
            col.caption(f"{freshness} · {age:.1f}s" if age is not None else freshness)
    else:
        st.info("Waiting for exchange-timestamped index and option ticks.")

    # Display-only exchange-time candles. These are deliberately not passed into
    # the paper strategy until session/calendar and full signal validation exist.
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

    cfg = get_config()
    enabled = bool((cfg or {}).get("enabled", 0))
    if enabled:
        if st.button("PAUSE NEW ENTRIES", type="primary", use_container_width=True):
            try:
                set_auto_paper_enabled(False, lot_size)
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    else:
        if st.button("ARM NEW PAPER ENTRIES", type="primary", use_container_width=True):
            try:
                set_auto_paper_enabled(True, lot_size)
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    st.caption("Backend risk policy: ₹1,500 maximum capital · 90% deployment cap · one open position · one lot · 0.5% risk/trade · 2% daily loss stop. These limits are not editable in the interface.")
    st.caption("Pausing prevents new entries; any existing simulated position continues to be checked for stop, target, reversal and end-of-day exits while the app and broker session remain available.")

    engine_status = "Automatic paper engine is paused."
    cfg = get_config()
    if cfg:
        try:
            engine_status = run_auto_paper_cycle(
                underlying, token, master, load_data, quote_fetcher,
                st.session_state["angel_api"], st.session_state["angel_client"],
                st.session_state["angel_jwt"],
                stream_connected=bool(stream.get("thread_alive") and str(stream.get("status", "")).lower() == "connected"),
                exchange_candles=live_bars,
            )
        except Exception as exc:
            engine_status = f"BLOCKED safely: {type(exc).__name__}."
    if "blocked" in engine_status.lower() or "paused" in engine_status.lower() or "waiting" in engine_status.lower():
        st.warning(engine_status)
    else:
        st.info(engine_status)

    dashboard = get_auto_paper_dashboard()
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Paper balance", f"₹{dashboard['balance']:,.2f}")
    m2.metric("Realised P&L", f"₹{dashboard['realised_pnl']:+,.2f}")
    m3.metric("Today's P&L", f"₹{dashboard['daily_pnl']:+,.2f}")
    m4.metric("Open positions", str(dashboard["open_positions"]))

    if dashboard["open_trade"]:
        trade = dashboard["open_trade"]
        st.markdown("**Open paper position**")
        if dashboard.get("open_trade_kind") == "option":
            label = f"{trade['option_symbol']} · BUY {trade['lots']} lot"
        else:
            label = f"{trade['symbol']} · {trade['side']} {trade['lots']} futures lot(s)"
        st.write(
            f"{label} · Entry ₹{float(trade['entry']):,.2f} · "
            f"Stop ₹{float(trade['stop']):,.2f} · Target ₹{float(trade['target']):,.2f}"
        )
    trades = dashboard["trades"]
    if not trades.empty:
        st.markdown("**Paper trade history**")
        st.dataframe(trades, use_container_width=True, hide_index=True)
        st.download_button(
            "Export paper history", trades.to_csv(index=False),
            "automatic_fno_paper_history.csv", "text/csv",
        )

    st.caption(
        "New entries remain fail-closed: Yahoo historical candles are not verified exchange-time signal bars, "
        "and the app does not independently verify NSE holiday/special sessions. The engine can monitor/manage "
        "an existing simulated option position using fresh Angel One option quotes, but it will not open a new "
        "position until those backend gates are genuinely satisfied. Keep this page open; Streamlit Cloud is not "
        "an always-on unattended worker. Real-money trading is not implemented."
    )
