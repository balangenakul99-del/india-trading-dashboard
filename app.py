import math
import socket
import uuid

import requests
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st
import yfinance as yf
from fno_auto import page_auto_fno
from ai_scenario_lab import page_scenario_lab
from megabull_api import get_megabull_api_key, get_instrument_master, get_ltp, get_index_token
from backend.angel_stream import AngelOneStreamManager, classify_tick_freshness
from ui_theme import apply_theme

IST = ZoneInfo("Asia/Kolkata")
st.set_page_config(page_title="India Trading Desk", page_icon="📈", layout="wide")

apply_theme()

st.title("🇮🇳 India Trading Desk")
st.caption("NSE research • opening-range setups • risk controls • backtesting • paper trading")
st.warning("Research and simulation only. No live order placement. Yahoo Finance data may be delayed, incomplete or rate-limited.")

INDEXES = {"NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "SENSEX": "^BSESN"}

def ticker_for(symbol):
    s = symbol.strip().upper()
    if s in INDEXES:
        return INDEXES[s]
    if s.startswith("^") or "." in s:
        return s
    return s + ".NS"

@st.cache_data(ttl=20, show_spinner=False)
def load_data(symbol, period="5d", interval="5m"):
    try:
        df = yf.download(ticker_for(symbol), period=period, interval=interval,
                         auto_adjust=True, progress=False, threads=False)
        if df is None or df.empty:
            return pd.DataFrame()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.columns = [str(c).title() for c in df.columns]
        needed = ["Open", "High", "Low", "Close", "Volume"]
        if not all(c in df.columns for c in needed):
            return pd.DataFrame()
        df = df[needed].dropna(subset=["Open", "High", "Low", "Close"])
        idx = pd.to_datetime(df.index)
        if idx.tz is None:
            idx = idx.tz_localize("UTC")
        df.index = idx.tz_convert(IST)
        return df.sort_index()
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=20, show_spinner=False)
def load_yahoo_intraday(symbol):
    """Fetch latest available 1-minute Yahoo Finance candles; not guaranteed real-time."""
    try:
        df = yf.download(ticker_for(symbol), period="1d", interval="1m",
                         auto_adjust=True, progress=False, threads=False,
                         timeout=12, multi_level_index=False)
        if df is None or df.empty:
            return pd.DataFrame()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.columns = [str(col).title() for col in df.columns]
        required = ["Open", "High", "Low", "Close", "Volume"]
        if not all(col in df.columns for col in required):
            return pd.DataFrame()
        df = df[required].dropna(subset=["Close"])
        idx = pd.to_datetime(df.index)
        if idx.tz is None:
            idx = idx.tz_localize("UTC")
        df.index = idx.tz_convert(IST)
        return df.sort_index()
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=12, show_spinner=False)
def load_megabull_index_snapshot(api_key):
    """Fetch current MegaBull index LTP snapshots; API has no exchange timestamp."""
    master = get_instrument_master(api_key)
    rows = []
    for underlying, label in (("NIFTY", "NIFTY 50"), ("BANKNIFTY", "BANK NIFTY")):
        try:
            token = get_index_token(master, underlying)
            quote = get_ltp(api_key, token)
            rows.append({"Index": label, "LTP": float(quote["ltp"]),
                         "Fetched at": quote["fetched_at"], "Token": token})
        except Exception:
            continue
    return pd.DataFrame(rows)


def render_yahoo_live_quotes():
    st.markdown("#### Yahoo Finance market snapshot")
    st.caption("Screen refreshes every 15 seconds; Yahoo requests are cached for 20 seconds to limit calls. Yahoo may update less frequently and is not a streaming feed.")
    cols = st.columns(len(INDEXES))
    for col, name in zip(cols, INDEXES):
        d = load_yahoo_intraday(name)
        with col:
            if d.empty:
                st.metric(name, "Unavailable")
            else:
                latest = float(d["Close"].iloc[-1])
                previous = float(d["Close"].iloc[-2]) if len(d) > 1 else latest
                pct = ((latest / previous) - 1) * 100 if previous else 0
                st.metric(name, f"{latest:,.2f}", f"{pct:+.2f}%")
                st.caption(d.index[-1].strftime("%d %b, %I:%M:%S %p IST"))

    # When the user's free MegaBull key is configured, show a second LTP source.
    # It is a REST snapshot, not a verified exchange-timestamped streaming feed.
    api_key = get_megabull_api_key()
    if api_key:
        try:
            snapshot = load_megabull_index_snapshot(api_key)
            if not snapshot.empty:
                st.markdown("**MegaBull index LTP snapshots**")
                cols = st.columns(len(snapshot))
                for col, (_, row) in zip(cols, snapshot.iterrows()):
                    col.metric(str(row["Index"]), f"₹{float(row['LTP']):,.2f}")
                    col.caption(f"API fetch: {row['Fetched at']} IST · no exchange timestamp")
        except Exception as exc:
            st.caption(f"MegaBull snapshot temporarily unavailable: {exc}")

def latest_session(df):
    if df.empty:
        return df
    return df[df.index.date == df.index[-1].date()]

def opening_range(df, minutes=15):
    day = latest_session(df)
    if day.empty:
        return None
    d = day.index[-1].date()
    start = pd.Timestamp(datetime.combine(d, time(9, 15)), tz=IST)
    end = start + pd.Timedelta(minutes=minutes)
    bars = day[(day.index >= start) & (day.index < end)]
    if len(bars) < minutes // 5:
        return None
    return {"high": float(bars.High.max()), "low": float(bars.Low.min()),
            "bars": bars, "day": day, "end": end}

def orb_signal(df, minutes=15):
    orb = opening_range(df, minutes)
    if orb is None:
        return None
    after = orb["day"][orb["day"].index >= orb["end"]]
    if after.empty:
        return {"status": "Waiting for breakout", **orb}
    last = after.iloc[-1]
    signal = bool(float(last.Close) > orb["high"])
    return {"status": "Breakout above OR high" if signal else "No confirmed breakout",
            "last_close": float(last.Close), "last_time": after.index[-1],
            "signal": signal, **orb}

def money(x):
    return f"₹{x:,.2f}"

@st.fragment(run_every="15s")
def page_dashboard():
    now = datetime.now(IST)
    market_minutes = now.hour * 60 + now.minute
    weekday = now.weekday() < 5
    in_session = weekday and (9 * 60 + 15 <= market_minutes <= 15 * 60 + 30)

    st.markdown(
        """
        <div class="dashboard-hero">
          <div class="dashboard-kicker">INDIA MARKETS / LIVE WORKSPACE</div>
          <div class="dashboard-heading">Market overview</div>
          <div class="dashboard-subtitle">A focused view of index direction, watchlist activity and market-data freshness.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    left, right = st.columns([1.7, 1], gap="large")
    with left:
        st.markdown("#### Index monitor")
        render_yahoo_live_quotes()
        st.caption("Yahoo Finance snapshot • screen refresh every 15 seconds • data fetch cached for 20 seconds • quotes may be delayed, incomplete or rate-limited.")
    with right:
        st.markdown("#### Session monitor")
        status = "Within regular trading hours" if in_session else "Outside regular trading hours"
        st.metric("NSE session estimate", "IN SESSION" if in_session else "OFF SESSION")
        st.caption(status + " • Weekday/time check only; exchange holidays are not checked.")
        st.metric("India time", now.strftime("%I:%M:%S %p"))
        st.caption(now.strftime("%A, %d %B %Y") + " • IST")

    st.divider()
    st.markdown("#### Watchlist chart")
    controls = st.columns([1.2, 1, 2])
    with controls[0]:
        symbol = st.text_input("NSE symbol", "RELIANCE", key="dash_symbol").strip().upper()
    with controls[1]:
        chart_period = st.selectbox("View", ["1 day", "5 days"], index=0, key="dash_period")
    with controls[2]:
        st.caption("Indicative market data from Yahoo Finance. Not an exchange-grade streaming feed.")

    period = "1d" if chart_period == "1 day" else "5d"
    interval = "1m" if period == "1d" else "5m"
    d = load_data(symbol, period, interval) if symbol else pd.DataFrame()

    if d.empty:
        st.info("No chart data is available for this symbol right now. Check the NSE symbol or try again later.")
    else:
        latest = float(d["Close"].iloc[-1])
        first = float(d["Close"].iloc[0])
        change = latest - first
        change_pct = (change / first * 100) if first else 0.0
        high = float(d["High"].max())
        low = float(d["Low"].min())
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Latest close", money(latest), f"{change:+.2f} ({change_pct:+.2f}%)")
        m2.metric("Period high", money(high))
        m3.metric("Period low", money(low))
        m4.metric("Candles", f"{len(d):,}")

        chart_data = d.reset_index()
        time_column = chart_data.columns[0]
        chart = px.line(
            chart_data,
            x=time_column,
            y="Close",
            title=f"{symbol} · {chart_period} price movement",
        )
        chart.update_traces(line={"width": 2}, hovertemplate="₹%{y:,.2f}<extra></extra>")
        chart.update_layout(
            height=390,
            margin={"l": 8, "r": 8, "t": 48, "b": 8},
            showlegend=False,
            xaxis_title=None,
            yaxis_title="Price (₹)",
            hovermode="x unified",
        )
        chart.update_xaxes(showgrid=False)
        chart.update_yaxes(tickprefix="₹", separatethousands=True, gridcolor="rgba(148,163,184,0.12)")
        st.plotly_chart(chart, use_container_width=True, config={"displayModeBar": False})
        st.caption(
            f"Latest available candle: {d.index[-1].strftime('%d %b %Y, %I:%M:%S %p IST')} "
            "• Data availability and timestamps are controlled by Yahoo Finance."
        )

    st.divider()
    st.caption("PAPER MODE ONLY • No live order placement • Verify prices independently before making any financial decision.")

@st.fragment(run_every="60s")
def page_scanner():
    st.subheader("Opening-range scanner · auto-refresh")
    raw = st.text_input("NSE symbols (comma-separated)", "RELIANCE, HDFCBANK, ICICIBANK, INFY, TCS")
    minutes = st.selectbox("Opening range", [15, 30], index=0)
    rows = []
    symbols = list(dict.fromkeys(x.strip().upper() for x in raw.split(",") if x.strip()))
    for symbol in symbols[:20]:
        d = load_data(symbol, "5d", "5m")
        result = orb_signal(d, minutes)
        if result is None:
            rows.append({"Symbol": symbol, "Status": "Insufficient opening-range data",
                         "Latest candle": "Unavailable"})
        else:
            rows.append({"Symbol": symbol, "Status": result["status"],
                         "OR High": round(result["high"], 2), "OR Low": round(result["low"], 2),
                         "Last Close": round(result.get("last_close", float("nan")), 2),
                         "Latest candle": d.index[-1].strftime("%d %b %I:%M %p IST")})
    if rows:
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    st.caption("Auto-refreshes every 60 seconds while this workspace is open. Yahoo candles are cached for 20 seconds and may be delayed. Watchlist only (maximum 25 symbols), not a full-NSE scan. Signals use the latest available 5-minute candle.")

@st.fragment(run_every="15s")
def page_entry_exit():
    st.subheader("Entry & exit planner · auto-refresh")
    symbol = st.text_input("NSE symbol", "RELIANCE", key="plan_symbol")
    minutes = st.selectbox("Opening-range minutes", [15, 30], key="plan_minutes")
    d = load_data(symbol, "5d", "5m")
    result = orb_signal(d, minutes)
    if result is None:
        st.info("Opening-range data is not available yet for this symbol/session.")
        return
    entry = result.get("last_close", float("nan"))
    stop = (result["high"] + result["low"]) / 2
    risk = entry - stop if not math.isnan(entry) else float("nan")
    target = entry + 2 * risk if risk > 0 else float("nan")
    a, b, c = st.columns(3)
    a.metric("OR high", f"{result['high']:.2f}")
    b.metric("OR low", f"{result['low']:.2f}")
    c.metric("Signal", result["status"])
    if result.get("signal"):
        st.success(f"Illustrative entry trigger: {entry:.2f}")
        st.write(f"Default stop (OR midpoint): **{stop:.2f}**")
        st.write(f"Default target (2R): **{target:.2f}**")
    else:
        st.info("No confirmed long breakout at the latest completed candle.")
    st.caption(f"Latest available Yahoo candle: {d.index[-1].strftime('%d %b %Y, %I:%M:%S %p IST')} · screen refreshes every 15 seconds; Yahoo cache is 20 seconds.")
    st.caption("Long-only illustration. The default stop and target are planning rules, not a recommendation. Confirm liquidity, slippage and risk before any trade.")

@st.fragment(run_every="15s")
def render_live_reference_quote(symbol, title):
    """Show the latest available Yahoo 1-minute reference snapshot."""
    st.markdown(f"**{title} · live reference snapshot**")
    data = load_yahoo_intraday(symbol) if symbol else pd.DataFrame()
    if data.empty:
        st.caption("Latest Yahoo reference quote unavailable.")
        return
    latest = float(data["Close"].iloc[-1])
    previous = float(data["Close"].iloc[-2]) if len(data) > 1 else latest
    change_pct = ((latest / previous) - 1) * 100 if previous else 0.0
    a, b = st.columns([1, 2])
    a.metric("Latest available price", f"₹{latest:,.2f}", f"{change_pct:+.2f}%")
    b.caption(f"Candle timestamp: {data.index[-1].strftime('%d %b %Y, %I:%M:%S %p IST')} · Yahoo cache 20 seconds; not a verified exchange tick.")


def page_risk():
    st.subheader("Position sizing & risk")
    live_symbol = st.text_input("Live reference symbol", "NIFTY 50", key="risk_live_symbol")
    render_live_reference_quote(live_symbol, "Risk Manager")
    c1, c2 = st.columns(2)
    capital = c1.number_input("Trading capital (₹)", min_value=0.0, value=1500.0, step=100.0)
    risk_pct = c2.number_input("Risk per trade (%)", min_value=0.01, max_value=10.0, value=0.75, step=0.05)
    c3, c4 = st.columns(2)
    entry = c3.number_input("Entry price (₹)", min_value=0.01, value=1000.0, step=1.0)
    stop = c4.number_input("Stop price (₹)", min_value=0.0, value=990.0, step=1.0)
    if entry <= stop:
        st.error("For a long trade, stop must be below entry.")
        return
    risk_budget = capital * risk_pct / 100
    per_share = entry - stop
    qty = math.floor(risk_budget / per_share)
    st.metric("Maximum quantity by risk", f"{qty:,} shares")
    st.write(f"Risk budget: **{money(risk_budget)}**")
    st.write(f"Estimated position value: **{money(qty * entry)}**")
    st.write(f"Planned loss at stop (before costs/slippage): **{money(qty * per_share)}**")
    st.metric("Capital utilisation", f"{(qty * entry / capital * 100):.1f}%" if capital > 0 else "—")
    st.metric("Within capital budget", "YES" if qty * entry <= capital else "NO")
    st.caption("Default capital is ₹1,500 as a paper-planning example. This is a cash-share calculator, not an F&O lot calculator. It excludes brokerage, taxes, slippage, lot sizes and portfolio correlation.")

def backtest_orb(df, minutes=15):
    if df.empty:
        return pd.DataFrame()
    trades = []
    for day_date in sorted(set(df.index.date)):
        day = df[df.index.date == day_date]
        start = pd.Timestamp(datetime.combine(day_date, time(9, 15)), tz=IST)
        end = start + pd.Timedelta(minutes=minutes)
        orb = day[(day.index >= start) & (day.index < end)]
        if len(orb) < minutes // 5:
            continue
        hi, lo = float(orb.High.max()), float(orb.Low.min())
        after = day[day.index >= end]
        entry_row = None
        for ts, bar in after.iterrows():
            if float(bar.Close) > hi:
                entry_row = (ts, bar)
                break
        if entry_row is None:
            continue
        entry_time, bar = entry_row
        entry = float(bar.Close)
        stop = (hi + lo) / 2
        unit_risk = entry - stop
        if unit_risk <= 0:
            continue
        target = entry + 2 * unit_risk
        exit_price, reason = float(day.Close.iloc[-1]), "Session close"
        for _, candle in after[after.index > entry_time].iterrows():
            hit_stop = float(candle.Low) <= stop
            hit_target = float(candle.High) >= target
            if hit_stop:
                exit_price, reason = stop, "Stop"
                break
            if hit_target:
                exit_price, reason = target, "Target"
                break
        trades.append({"Date": str(day_date), "Entry": entry, "Stop": stop, "Target": target,
                       "Exit": exit_price, "Exit reason": reason,
                       "R multiple": (exit_price - entry) / unit_risk})
    return pd.DataFrame(trades)

def page_time_machine():
    st.subheader("Time Machine — historical ORB replay")
    symbol = st.text_input("NSE symbol", "RELIANCE", key="tm_symbol")
    render_live_reference_quote(symbol, "Time Machine")
    st.caption("The live reference quote is separate from the historical backtest; it does not alter past trades or bootstrap results.")
    minutes = st.selectbox("Opening range", [15, 30], key="tm_minutes")
    sims = st.number_input("Bootstrap resamples", 1000, 50000, 10000, 1000)
    if st.button("Run historical replay", type="primary"):
        with st.spinner("Downloading and replaying available 5-minute data…"):
            d = load_data(symbol, "60d", "5m")
            trades = backtest_orb(d, minutes)
        if trades.empty:
            st.warning("No eligible breakout trades found in the available data.")
            return
        st.session_state["tm_trades"] = trades
        st.session_state["tm_symbol"] = symbol.upper()
        st.session_state["tm_sims"] = int(sims)
    trades = st.session_state.get("tm_trades")
    if trades is not None and not trades.empty:
        st.dataframe(trades, use_container_width=True, hide_index=True)
        vals = trades["R multiple"].to_numpy(dtype=float)
        rng = np.random.default_rng(42)
        samples = rng.choice(vals, size=(int(st.session_state["tm_sims"]), len(vals)), replace=True).sum(axis=1)
        a, b, c = st.columns(3)
        a.metric("Trades", len(vals))
        b.metric("Win rate", f"{(vals > 0).mean()*100:.1f}%")
        c.metric("Average R", f"{vals.mean():.2f}R")
        st.write(f"Bootstrap total-R median: **{np.median(samples):.2f}R**")
        st.write(f"5th–95th percentile: **{np.percentile(samples,5):.2f}R to {np.percentile(samples,95):.2f}R**")
        st.caption("Bootstrap resamples the observed trades with replacement; it does not create independent market sessions or prove future performance. Yahoo intraday history is limited and data quality may vary.")
        st.download_button("Download trade results CSV", trades.to_csv(index=False), "time_machine_trades.csv", "text/csv")

def page_paper():
    st.subheader("Paper trader · live mark-to-market")
    st.caption("Paper-only journal. Open positions are re-marked every 15 seconds from the latest available Yahoo candle. Stop/target exits are simulated at the observed candle close; this is not a guaranteed fill. Session records may be lost when the app restarts.")
    if "paper_trades" not in st.session_state:
        st.session_state.paper_trades = []
    with st.form("paper_form"):
        symbol = st.text_input("Symbol", "RELIANCE").upper()
        entry = st.number_input("Entry (₹)", min_value=0.01, value=1000.0)
        stop = st.number_input("Stop (₹)", min_value=0.0, value=990.0)
        target = st.number_input("Target (₹)", min_value=0.0, value=1020.0)
        qty = st.number_input("Quantity", min_value=1, value=1, step=1)
        submitted = st.form_submit_button("Add paper trade")
    if submitted:
        if not stop < entry < target:
            st.error("For a long trade, require stop < entry < target.")
        else:
            st.session_state.paper_trades.append({"Symbol": symbol, "Entry": entry, "Stop": stop,
                "Target": target, "Qty": int(qty), "Status": "OPEN", "Exit": None,
                "Mark": entry, "Exit reason": "", "Opened at": datetime.now(IST).isoformat(),
                "Closed at": ""})
            st.success("Paper trade added.")
    render_paper_trade_book()

@st.fragment(run_every="15s")
def render_paper_trade_book():
    if st.session_state.paper_trades:
        for i, trade in enumerate(st.session_state.paper_trades):
            with st.expander(f"{trade['Symbol']} — {trade['Status']}"):
                st.write(trade)
                if trade["Status"] == "OPEN":
                    d = load_data(trade["Symbol"], "1d", "1m")
                    quote = float(d.Close.iloc[-1]) if not d.empty else None
                    if quote is not None:
                        trade["Mark"] = quote
                        pnl = (quote - float(trade["Entry"])) * int(trade["Qty"])
                        st.metric("Latest available price", f"₹{quote:.2f}", f"{pnl:+,.2f} unrealised P/L")
                        # Close only on an observed candle close crossing the level.
                        # If a candle gaps beyond a level, the observed close is used.
                        opened_at = pd.to_datetime(trade.get("Opened at"), errors="coerce")
                        candle_is_newer_than_entry = pd.notna(opened_at) and d.index[-1] > opened_at
                        reason = ""
                        if candle_is_newer_than_entry:
                            reason = "Stop triggered on observed close" if quote <= float(trade["Stop"]) else (
                                "Target triggered on observed close" if quote >= float(trade["Target"]) else "")
                        if reason:
                            trade["Status"] = "CLOSED"
                            trade["Exit"] = quote
                            trade["Exit reason"] = reason
                            trade["Closed at"] = d.index[-1].strftime("%d-%b-%Y %H:%M:%S IST")
                            st.warning(f"Paper exit recorded: {reason} at ₹{quote:.2f}.")
                        elif not candle_is_newer_than_entry:
                            st.caption("Waiting for a price candle newer than this paper entry before automatic stop/target checks.")
                        else:
                            st.caption(f"Latest candle: {d.index[-1].strftime('%d %b %I:%M %p IST')}")
                    if trade["Status"] == "OPEN" and st.button("Close at latest available price", key=f"close_{i}"):
                        if quote is not None:
                            trade["Status"] = "CLOSED"
                            trade["Exit"] = quote
                            trade["Exit reason"] = "Manual paper close"
                            trade["Closed at"] = d.index[-1].strftime("%d-%b-%Y %H:%M:%S IST")
                            st.rerun()
        st.download_button("Download paper journal CSV",
            pd.DataFrame(st.session_state.paper_trades).to_csv(index=False),
            "paper_journal.csv", "text/csv")
    
@st.fragment(run_every="15s")
def page_alerts():
    st.subheader("Live price alert monitor · auto-refresh")
    symbol = st.text_input("Symbol", "RELIANCE", key="alert_symbol")
    level = st.number_input("Alert price (₹)", min_value=0.0, value=1000.0)
    direction = st.radio("Alert when price is", ["Above or equal to", "Below or equal to"], horizontal=True)
    d = load_data(symbol, "1d", "1m")
    if d.empty:
        st.warning("No quote available from Yahoo right now.")
    else:
        price = float(d.Close.iloc[-1])
        hit = price >= level if direction.startswith("Above") else price <= level
        st.metric("Latest available price", f"₹{price:.2f}", f"Alert level ₹{level:,.2f}")
        st.caption(f"Latest available candle: {d.index[-1].strftime('%d %b %Y, %I:%M:%S %p IST')}")
        if hit:
            st.success("ALERT CONDITION MET")
        else:
            st.info("Condition not met yet.")
    st.caption("Checks every 15 seconds while this workspace is open; Yahoo is cached for 20 seconds and is not a guaranteed real-time feed. No background execution or push notification when the app is closed.")

@st.cache_data(ttl=300, show_spinner=False)
def research_market_snapshot():
    """Five-minute cached Yahoo daily candles; indicative, not exchange streaming."""
    instruments = {
        "NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "SENSEX": "^BSESN",
        "NIFTY IT": "^CNXIT", "NIFTY AUTO": "^CNXAUTO", "NIFTY PHARMA": "^CNXPHARMA",
        "NIFTY FMCG": "^CNXFMCG", "NIFTY METAL": "^CNXMETAL", "NIFTY REALTY": "^CNXREALTY",
        "NIFTY ENERGY": "^CNXENERGY",
        "INDIA VIX": "^INDIAVIX",
    }
    rows = []
    for name, ticker in instruments.items():
        try:
            data = yf.download(ticker, period="5d", interval="1d", auto_adjust=True,
                               progress=False, threads=False, timeout=10,
                               multi_level_index=False)
            if data is None or data.empty or "Close" not in data.columns:
                continue
            close = pd.to_numeric(data["Close"], errors="coerce").dropna()
            if close.empty:
                continue
            latest = float(close.iloc[-1])
            previous = float(close.iloc[-2]) if len(close) > 1 else latest
            rows.append({"Instrument": name, "Latest": latest,
                         "Change %": ((latest / previous) - 1) * 100 if previous else 0.0,
                         "Candle date": pd.Timestamp(close.index[-1]).strftime("%d %b %Y")})
        except Exception:
            continue
    return pd.DataFrame(rows)


@st.cache_data(ttl=120, show_spinner=False)
def research_news_feed(symbol_query=""):
    """Read public RSS headlines; cache briefly and retain source links/timestamps."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    from urllib.parse import quote_plus

    feeds = [
        ("NSE Corporate Announcements", "https://archives.nseindia.com/content/RSS/Online_announcements.xml"),
        ("RBI Press Releases", "https://rbi.org.in/pressreleases_rss.xml"),
        ("SEBI Updates", "https://www.sebi.gov.in/sebirss.xml"),
        ("Google News · India Markets",
         "https://news.google.com/rss/search?q=" + quote_plus((symbol_query + " India stock market") if symbol_query else "India stock market Nifty Sensex") + "&hl=en-IN&gl=IN&ceid=IN:en"),
    ]
    items = []
    for source, url in feeds:
        try:
            response = requests.get(url, headers={"User-Agent": "IndiaTradingDesk/1.0 (personal market research)"},
                                    timeout=12)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            for node in root.findall(".//item")[:30]:
                title = (node.findtext("title") or "").strip()
                link = (node.findtext("link") or "").strip()
                description = (node.findtext("description") or "").strip()
                pub_date = (node.findtext("pubDate") or "").strip()
                if not title or not link:
                    continue
                published = None
                try:
                    published = parsedate_to_datetime(pub_date).astimezone(IST) if pub_date else None
                    published_text = published.strftime("%d %b %Y, %I:%M %p IST") if published else "Publisher timestamp unavailable"
                except Exception:
                    published_text = pub_date or "Publisher timestamp unavailable"
                text = title.lower()
                bullish_terms = ("beats estimates", "profit rises", "record profit", "buyback", "upgrade", "wins order", "inflow", "surge")
                bearish_terms = ("misses estimates", "loss widens", "downgrade", "default", "fraud", "probe", "outflow", "crash")
                bull = sum(term in text for term in bullish_terms)
                bear = sum(term in text for term in bearish_terms)
                tone = "Headline tone: positive words" if bull > bear else ("Headline tone: negative words" if bear > bull else "Headline tone: mixed / neutral")
                items.append({"Source": source, "Title": title, "Link": link,
                              "Published": published_text, "Tone": tone,
                              "_sort": published.isoformat() if published else ""})
        except Exception:
            continue
    unique = {}
    for item in items:
        unique[item["Link"]] = item
    return sorted(unique.values(), key=lambda x: x["_sort"], reverse=True)


def research_intraday_behavior(symbol):
    """Summarise the latest available 5-minute session; indicative Yahoo data."""
    data = load_data(symbol, "5d", "5m")
    if data.empty:
        return None
    day = latest_session(data)
    if len(day) < 5:
        return None
    close = pd.to_numeric(day["Close"], errors="coerce").dropna()
    if len(close) < 5:
        return None
    high = pd.to_numeric(day["High"], errors="coerce").reindex(close.index)
    low = pd.to_numeric(day["Low"], errors="coerce").reindex(close.index)
    opening = float(day["Open"].iloc[0])
    last = float(close.iloc[-1])
    ema9 = close.ewm(span=9, adjust=False).mean()
    ema21 = close.ewm(span=21, adjust=False).mean()
    delta = close.diff()
    gains = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    losses = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gains / losses.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    prev = float(close.iloc[-4]) if len(close) >= 4 else float(close.iloc[0])
    session_high = float(high.max())
    session_low = float(low.min())
    session_range = session_high - session_low
    range_position = ((last - session_low) / session_range * 100) if session_range > 0 else 50.0
    if last > float(ema9.iloc[-1]) > float(ema21.iloc[-1]):
        trend = "Intraday uptrend"
    elif last < float(ema9.iloc[-1]) < float(ema21.iloc[-1]):
        trend = "Intraday downtrend"
    else:
        trend = "Mixed / consolidating"
    if last > prev * 1.001:
        momentum = "Short-term momentum improving"
    elif last < prev * 0.999:
        momentum = "Short-term momentum weakening"
    else:
        momentum = "Short-term momentum broadly flat"
    return {
        "Symbol": symbol,
        "Last": last,
        "Session change %": ((last / opening) - 1) * 100 if opening else 0.0,
        "Session high": session_high,
        "Session low": session_low,
        "Range position %": range_position,
        "RSI": float(rsi.iloc[-1]) if pd.notna(rsi.iloc[-1]) else None,
        "Trend": trend,
        "Momentum": momentum,
        "Candle time": close.index[-1].strftime("%d %b, %I:%M %p IST"),
        "Session date": close.index[-1].strftime("%d %b %Y"),
    }


def research_market_read(market, nifty, bank):
    """Translate observable price/sector evidence into cautious plain-English context."""
    sectors = market[~market["Instrument"].isin(
        ["NIFTY 50", "BANK NIFTY", "SENSEX", "INDIA VIX"]
    )].copy() if not market.empty else pd.DataFrame()
    advancing = int((sectors["Change %"] > 0).sum()) if not sectors.empty else 0
    declining = int((sectors["Change %"] < 0).sum()) if not sectors.empty else 0
    total = len(sectors)
    breadth_pct = (advancing / total * 100) if total else None
    nifty_change = float(
        market.loc[market["Instrument"] == "NIFTY 50", "Change %"].iloc[0]
    ) if not market.empty and (market["Instrument"] == "NIFTY 50").any() else None
    vix_row = market[market["Instrument"] == "INDIA VIX"] if not market.empty else pd.DataFrame()
    vix_change = float(vix_row["Change %"].iloc[0]) if not vix_row.empty else None

    if total and breadth_pct >= 65 and nifty_change is not None and nifty_change > 0:
        regime = "Broad sector strength"
        behaviour = "The index rise is being supported by most tracked sectors. This is healthier participation than a rally carried by only one or two groups."
    elif total and breadth_pct <= 35 and nifty_change is not None and nifty_change < 0:
        regime = "Broad sector weakness"
        behaviour = "Selling is spread across most tracked sectors. That points to wider risk reduction rather than an isolated sector decline."
    elif total and breadth_pct <= 35 and nifty_change is not None and nifty_change > 0:
        regime = "Narrow / heavyweight-led rise"
        behaviour = "The headline index is positive while most tracked sectors are not. A small number of heavyweight groups may be masking weaker participation."
    elif total and breadth_pct >= 65 and nifty_change is not None and nifty_change < 0:
        regime = "Index / sector divergence"
        behaviour = "Most tracked sectors are positive while NIFTY is lower. Index-heavy constituents may be weighing on the headline number."
    else:
        regime = "Mixed participation"
        behaviour = "Sector participation is divided. The market does not yet show a clean, broad risk-on or risk-off message."

    if nifty is not None and bank is not None:
        relative = bank["Session change %"] - nifty["Session change %"]
        if relative > 0.25:
            bank_read = f"Bank Nifty is outperforming NIFTY by {relative:.2f} percentage points intraday."
        elif relative < -0.25:
            bank_read = f"Bank Nifty is underperforming NIFTY by {abs(relative):.2f} percentage points intraday."
        else:
            bank_read = "Bank Nifty and NIFTY are moving broadly together intraday."
    else:
        bank_read = "Bank-vs-NIFTY relative strength is unavailable."

    if vix_change is None:
        volatility_read = "India VIX comparison is unavailable from the current Yahoo snapshot."
    elif vix_change >= 5:
        volatility_read = f"India VIX is up {vix_change:.2f}%: option-market fear/expected volatility is rising; verify the actual VIX level and live option prices."
    elif vix_change <= -5:
        volatility_read = f"India VIX is down {abs(vix_change):.2f}%: expected volatility is easing in this snapshot."
    else:
        volatility_read = f"India VIX change is {vix_change:+.2f}%: no large daily change in this snapshot."

    return {
        "regime": regime, "behaviour": behaviour, "advancing": advancing,
        "declining": declining, "total": total, "breadth_pct": breadth_pct,
        "bank_read": bank_read, "volatility_read": volatility_read,
    }


def research_headline_theme(title):
    text = str(title).lower()
    themes = [
        (("rbi", "repo rate", "inflation", "gdp", "budget", "government", "fiscal"), "Macro / policy", "Rates, liquidity, currency and broad index sentiment"),
        (("sebi", "nse", "regulation", "circular", "ban", "surveillance"), "Regulation / exchange", "Affected securities, market access and sector-specific positioning"),
        (("result", "earnings", "profit", "revenue", "guidance", "dividend"), "Company / earnings", "The named company and its sector peers"),
        (("fii", "fpi", "dii", "foreign investor", "inflow", "outflow"), "Institutional flows", "Index heavyweights, financials, currency and market breadth"),
        (("crude", "oil", "rupee", "dollar", "bond yield", "war", "tariff"), "Global / commodity risk", "Energy, metals, exporters, importers and volatility"),
        (("merger", "acquisition", "buyback", "stake sale", "order win"), "Corporate action / deal", "The named company, counterparties and relevant sector"),
    ]
    for terms, theme, channel in themes:
        if any(term in text for term in terms):
            return theme, channel
    return "General market / company news", "Check the named securities and sector peers; price confirmation is required"


@st.fragment(run_every="60s")
def page_research():
    st.subheader("Market Behaviour & Reaction Centre")
    st.caption("The aim is to explain price action and participation—not just list headlines. Intraday indicators refresh every minute while this page is open; RSS headlines are cached for two minutes.")
    st.warning("Research and paper-trading context only. Yahoo data may be delayed, incomplete or rate-limited. Sentiment below is inferred from observable price/sector proxies; it is not a measurement of individual traders' thoughts or verified institutional positioning.")

    symbol = st.text_input("Stock / index news focus", "NIFTY 50", key="research_symbol").strip().upper()
    refresh_col, info_col = st.columns([1, 3])
    with refresh_col:
        refresh_now = st.button("Refresh market read", type="primary", key="research_refresh")
    if refresh_now:
        research_market_snapshot.clear()
        research_news_feed.clear()
        st.rerun()

    market = research_market_snapshot()
    nifty = research_intraday_behavior("^NSEI")
    bank = research_intraday_behavior("^NSEBANK")
    read = research_market_read(market, nifty, bank)

    st.markdown("#### 1 · What is the market doing?")
    if market.empty:
        st.info("Daily market snapshot is unavailable. Try again later.")
    else:
        index_rows = market[market["Instrument"].isin(["NIFTY 50", "BANK NIFTY", "SENSEX"])]
        cols = st.columns(max(1, len(index_rows)))
        for col, (_, row) in zip(cols, index_rows.iterrows()):
            col.metric(str(row["Instrument"]), f"{row['Latest']:,.2f}", f"{row['Change %']:+.2f}%")
            col.caption("Daily candle: " + str(row["Candle date"]))
    if nifty:
        a, b, c, d = st.columns(4)
        a.metric("NIFTY intraday", f"{nifty['Session change %']:+.2f}%")
        b.metric("Intraday structure", nifty["Trend"])
        c.metric("RSI (14)", f"{nifty['RSI']:.1f}" if nifty["RSI"] is not None else "Unavailable")
        d.metric("Position in session range", f"{nifty['Range position %']:.0f}%")
        st.caption(f"Latest NIFTY 5-minute candle: {nifty['Candle time']} · {nifty['Momentum']}. Session high {nifty['Session high']:,.2f}; low {nifty['Session low']:,.2f}.")
    else:
        st.info("NIFTY intraday behaviour is unavailable from Yahoo right now.")
    if bank:
        st.caption(f"BANK NIFTY: {bank['Trend']} · {bank['Session change %']:+.2f}% from its first available session candle · {bank['Momentum']}.")
    st.markdown("#### 2 · What does participation suggest?")
    if read["total"]:
        x, y, z = st.columns(3)
        x.metric("Tracked sectors advancing", f"{read['advancing']} / {read['total']}")
        y.metric("Tracked sectors declining", f"{read['declining']} / {read['total']}")
        z.metric("Sector breadth", f"{read['breadth_pct']:.0f}% positive")
        st.markdown(f"**Market regime: {read['regime']}**")
        st.write(read["behaviour"])
        st.write(read["bank_read"])
        st.write(read["volatility_read"])
        st.caption("Breadth here means the share of tracked sector indices advancing—not the official NSE advances/declines count across all listed shares.")
        sectors = market[~market["Instrument"].isin(
            ["NIFTY 50", "BANK NIFTY", "SENSEX", "INDIA VIX"]
        )].sort_values("Change %", ascending=False)
        if not sectors.empty:
            st.markdown("**Sector leadership and laggards**")
            st.dataframe(sectors, use_container_width=True, hide_index=True,
                         column_config={"Latest": st.column_config.NumberColumn(format="%.2f"),
                                        "Change %": st.column_config.NumberColumn(format="%.2f%%")})
    else:
        st.info("Sector participation cannot be assessed until sector-index data is available.")

    st.markdown("#### 3 · What are traders reacting to?")
    if nifty:
        if nifty["Trend"] == "Intraday uptrend" and nifty["Range position %"] >= 70:
            reaction = "Buyers have kept price near the upper part of the session range while the short EMAs are aligned upward. That is consistent with sustained intraday demand, but it does not reveal who is buying."
        elif nifty["Trend"] == "Intraday downtrend" and nifty["Range position %"] <= 30:
            reaction = "Sellers have kept price near the lower part of the session range while the short EMAs are aligned downward. That is consistent with sustained selling pressure, but it does not identify the sellers."
        elif nifty["Trend"] == "Mixed / consolidating":
            reaction = "Short EMAs are not aligned. Participants may be waiting for clearer direction; avoid treating a single candle or headline as confirmation."
        else:
            reaction = "Price structure and session location are not fully aligned. This can happen during a pullback, rebound or choppy session; wait for follow-through."
        st.write(reaction)
    else:
        st.write("Participant reaction cannot be inferred without a usable intraday price series.")
    if read["total"] and read["breadth_pct"] is not None:
        if read["breadth_pct"] >= 65:
            st.write("The tracked sector set shows broad positive participation, a proxy for wider risk appetite.")
        elif read["breadth_pct"] <= 35:
            st.write("The tracked sector set shows weak participation, a proxy for defensive or risk-reducing behaviour.")
        else:
            st.write("The tracked sector set is split; there is no clear broad participation signal.")

    st.markdown("#### 4 · What could happen next?")
    if nifty and read["total"]:
        st.markdown("**Bullish continuation — confirmation needed**")
        st.write(f"Evidence to watch: NIFTY holding above its intraday short-EMA structure ({nifty['Trend']}) and sector breadth improving beyond the current {read['breadth_pct']:.0f}%. Invalidation: a sustained move below the session midpoint / short-EMA structure with breadth deteriorating.")
        st.markdown("**Bearish continuation — confirmation needed**")
        st.write(f"Evidence to watch: NIFTY losing its intraday short-EMA structure and more tracked sectors turning negative. Invalidation: recovery above the short-EMA structure with breadth broadening.")
        st.markdown("**Sideways / wait**")
        st.write("If price keeps crossing its short EMAs and sector breadth remains mixed, treat the session as range-bound until a sustained breakout or breakdown appears.")
        st.caption("These are conditional scenarios, not probability forecasts or buy/sell calls. The page does not yet calculate official breadth, FII/DII flows, order-book pressure or verified participant positions.")
    else:
        st.info("Scenario analysis will appear when both intraday and sector data are available.")

    st.divider()
    st.markdown("#### 5 · News and likely transmission channel")
    st.caption("This section classifies the subject of each headline and explains where to check for a market reaction. It does not claim the headline caused a price move.")
    headlines = research_news_feed(symbol if symbol and symbol != "NIFTY 50" else "")
    if headlines:
        for item in headlines[:20]:
            theme, channel = research_headline_theme(item["Title"])
            with st.container(border=True):
                st.markdown(f"**{item['Title']}**")
                st.caption(f"{item['Source']} · {item['Published']} · {theme}")
                st.write("**Potential transmission:** " + channel)
                st.markdown(f"[Open original source]({item['Link']})")
    else:
        st.info("No RSS headlines could be retrieved. The feeds may be temporarily unavailable from the hosting server.")

    st.divider()
    st.markdown("#### Research notes")
    notes = st.text_area("Your market thesis: evidence, reaction and invalidation", height=150,
                         placeholder=f"For {symbol}: What moved? Which sectors confirmed it? What would prove this view wrong?")
    st.download_button("Download research notes", notes, "market_research_notes.txt", "text/plain")
    st.caption("Data limitations: the sector breadth measure uses a small set of Yahoo sector indices; it is not whole-market breadth. FII/DII, official advances/declines, full option-chain OI shifts and order-book behaviour are not yet integrated. No live orders are placed.")

def normal_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def black_scholes(spot, strike, days, rate_pct, iv_pct, option_type):
    """European Black-Scholes estimate; assumes no dividends."""
    if spot <= 0 or strike <= 0 or days <= 0 or iv_pct <= 0:
        return None
    t = days / 365.0
    r = rate_pct / 100.0
    sigma = iv_pct / 100.0
    root_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t) / (sigma * root_t)
    d2 = d1 - sigma * root_t
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    if option_type == "CE":
        price = spot * normal_cdf(d1) - strike * math.exp(-r * t) * normal_cdf(d2)
        delta = normal_cdf(d1)
    else:
        price = strike * math.exp(-r * t) * normal_cdf(-d2) - spot * normal_cdf(-d1)
        delta = normal_cdf(d1) - 1.0
    gamma = pdf / (spot * sigma * root_t)
    vega = spot * pdf * root_t / 100.0
    theta_annual = -(spot * pdf * sigma) / (2 * root_t)
    if option_type == "CE":
        theta_annual -= r * strike * math.exp(-r * t) * normal_cdf(d2)
    else:
        theta_annual += r * strike * math.exp(-r * t) * normal_cdf(-d2)
    theta_daily = theta_annual / 365.0
    return {"Theoretical premium": price, "Delta": delta, "Gamma": gamma,
            "Theta/day": theta_daily, "Vega per 1 IV point": vega}


ANGEL_BASE = "https://apiconnect.angelone.in"
ANGEL_MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"

@st.cache_data(ttl=86400, show_spinner=False)
def angel_instrument_master():
    response = requests.get(ANGEL_MASTER_URL, timeout=45)
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or not rows:
        raise ValueError("Angel One instrument master returned no rows.")
    return pd.DataFrame(rows)

def angel_headers(api_key, client_code=None, jwt=None, feed_token=None):
    try:
        public_ip = requests.get("https://api.ipify.org", timeout=5).text.strip()
    except Exception:
        public_ip = "127.0.0.1"
    try:
        local_ip = socket.gethostbyname(socket.gethostname())
    except Exception:
        local_ip = "127.0.0.1"
    mac = ":".join(f"{(uuid.getnode() >> ele) & 0xff:02x}" for ele in range(40, -1, -8))
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-PrivateKey": api_key,
        "X-ClientLocalIP": local_ip,
        "X-ClientPublicIP": public_ip,
        "X-MACAddress": mac,
    }
    if client_code:
        headers["X-ClientCode"] = client_code
    if jwt:
        headers["Authorization"] = f"Bearer {jwt}"
    if feed_token:
        headers["X-FeedToken"] = feed_token
    return headers

def angel_login(api_key, client_code, mpin, totp):
    url = ANGEL_BASE + "/rest/auth/angelbroking/user/v1/loginByPassword"
    response = requests.post(
        url,
        headers=angel_headers(api_key, client_code),
        json={"clientcode": client_code, "password": mpin, "totp": totp},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("status") or not payload.get("data", {}).get("jwtToken"):
        raise RuntimeError(payload.get("message") or payload.get("errorcode") or "Angel One login failed.")
    return payload["data"]

def angel_get(path, api_key, client_code, jwt, params=None):
    allowed = {
        "/rest/secure/angelbroking/marketData/v1/putCallRatio",
    }
    if path not in allowed:
        raise ValueError("This read-only connection does not permit that endpoint.")
    response = requests.get(
        ANGEL_BASE + path,
        headers=angel_headers(api_key, client_code, jwt),
        params=params,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("status"):
        raise RuntimeError(payload.get("message") or payload.get("errorcode") or "Angel One API returned an error.")
    return payload.get("data", [])

def angel_post(path, body, api_key, client_code, jwt):
    allowed = {
        "/rest/secure/angelbroking/market/v1/quote/",
        "/rest/secure/angelbroking/marketData/v1/optionGreek",
        "/rest/secure/angelbroking/marketData/v1/OIBuildup",
    }
    if path not in allowed:
        raise ValueError("This read-only connection does not permit that endpoint.")
    response = requests.post(
        ANGEL_BASE + path,
        headers=angel_headers(api_key, client_code, jwt),
        json=body,
        timeout=25,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("status"):
        raise RuntimeError(payload.get("message") or payload.get("errorcode") or "Angel One API returned an error.")
    return payload.get("data", {})

def angel_full_quotes(tokens, api_key, client_code, jwt, batch_size=50):
    rows = []
    for offset in range(0, len(tokens), batch_size):
        batch = [str(t) for t in tokens[offset:offset + batch_size]]
        result = angel_post(
            "/rest/secure/angelbroking/market/v1/quote/",
            {"mode": "FULL", "exchangeTokens": {"NFO": batch}},
            api_key, client_code, jwt,
        )
        rows.extend(result.get("fetched", []))
        unfetched = result.get("unfetched", [])
        if unfetched:
            st.warning(f"{len(unfetched)} instrument quote(s) were not returned by Angel One.")
    return rows

@st.fragment(run_every="2s")
def render_angel_stream_status():
    manager = st.session_state.get("angel_stream_manager")
    if manager is None:
        st.info("WebSocket stream is not running.")
        return
    snapshot = manager.snapshot()
    status = snapshot["status"].upper()
    if status == "CONNECTED":
        st.success("Angel One WebSocket connected · read-only")
    elif status in ("ERROR", "CLOSED", "STOPPED"):
        st.warning(f"Angel One stream: {status} · {snapshot['status_detail']}")
    else:
        st.info(f"Angel One stream: {status} · {snapshot['status_detail']}")
    ticks = snapshot["ticks"]
    if not ticks:
        st.caption("Waiting for the first exchange tick. A successful socket connection alone is not a live quote.")
        return
    now = datetime.now(IST)
    labels = {"99926000": "NIFTY 50", "99926009": "BANK NIFTY"}
    columns = st.columns(max(1, len(ticks)))
    for col, tick in zip(columns, ticks):
        freshness, age = classify_tick_freshness(tick, now=now)
        label = labels.get(str(tick["instrument_token"]), str(tick["instrument_token"]))
        with col:
            col.metric(label, f"₹{float(tick['ltp']):,.2f}")
            age_text = f"{age:.1f}s old" if age is not None else "timestamp invalid"
            if freshness == "FRESH":
                col.caption(f"FRESH · exchange tick {age_text}")
            elif freshness == "STALE":
                col.warning(f"STALE · rejected · {age_text}")
            elif freshness == "FUTURE":
                col.warning(f"FUTURE timestamp · rejected · {age_text}")
            else:
                col.error("Invalid exchange timestamp · rejected")
            col.caption(f"Exchange time: {tick.get('exchange_timestamp', '—')}")
    if not any(classify_tick_freshness(tick, now=now)[0] == "FRESH" for tick in ticks):
        st.error("No fresh exchange-timestamped prices are available. The trading engine must not use these ticks.")

def render_angel_stream_controls(api_key, client_code, jwt, feed_token):
    st.markdown("#### Angel One live WebSocket · primary index feed")
    st.caption("Read-only streaming for NIFTY 50 and BANK NIFTY. The feed runs in this app session only; it is not an unattended background service.")
    manager = st.session_state.get("angel_stream_manager")
    if manager is None:
        manager = AngelOneStreamManager()
        st.session_state["angel_stream_manager"] = manager
    left, right = st.columns(2)
    with left:
        if st.button("Start live index stream", key="angel_stream_start", disabled=not bool(feed_token)):
            try:
                started = manager.start(
                    api_key=api_key, client_code=client_code,
                    jwt_token=jwt, feed_token=feed_token,
                    token_groups=[{"exchangeType": 1, "tokens": ["99926000", "99926009"]}],
                )
                if started:
                    st.success("Stream worker started.")
                else:
                    st.info("Stream is already running.")
            except Exception as exc:
                st.error(f"Could not start stream ({type(exc).__name__}).")
    with right:
        if st.button("Stop live index stream", key="angel_stream_stop"):
            manager.stop()
            st.info("Angel One stream disconnected.")
    render_angel_stream_status()


def page_angel_live():
    st.markdown("#### Angel One SmartAPI — read-only connection")
    st.info("This connector calls only login and market-data endpoints. It contains no place-order, modify-order or cancel-order function. Paper trades remain simulated.")
    saved_api = ""
    try:
        saved_api = st.secrets.get("ANGEL_API_KEY", "")
    except Exception:
        pass
    if st.session_state.get("angel_jwt"):
        st.success("Angel One SmartAPI session is active for this Streamlit session.")
        st.caption("Authentication tokens are held only in this session's memory and are not written to GitHub or a file.")
        if st.button("Disconnect Angel One session", key="angel_disconnect"):
            stream_manager = st.session_state.get("angel_stream_manager")
            if stream_manager is not None:
                stream_manager.stop()
                st.session_state.pop("angel_stream_manager", None)
            for key in ["angel_jwt", "angel_feed", "angel_client", "angel_api", "angel_login_time"]:
                st.session_state.pop(key, None)
            st.rerun()
    else:
        st.caption("Use an Angel One SmartAPI key. You may put only the API key in Streamlit Secrets as ANGEL_API_KEY; enter your client code, MPIN and current TOTP below. Never paste credentials into GitHub or this chat.")
        with st.form("angel_login_form"):
            api_key = st.text_input("SmartAPI API key", value=saved_api, type="password")
            client_code = st.text_input("Angel One client code")
            mpin = st.text_input("Angel One MPIN", type="password")
            totp = st.text_input("Current 6-digit TOTP", max_chars=6, type="password")
            login_clicked = st.form_submit_button("Connect read-only market data")
        if login_clicked:
            if not all([api_key.strip(), client_code.strip(), mpin.strip(), totp.strip()]):
                st.error("Please complete all four fields.")
            elif not totp.strip().isdigit() or len(totp.strip()) != 6:
                st.error("TOTP must be the current 6-digit code from your authenticator.")
            else:
                try:
                    with st.spinner("Authenticating with Angel One..."):
                        session = angel_login(api_key.strip(), client_code.strip(), mpin.strip(), totp.strip())
                    st.session_state["angel_jwt"] = session["jwtToken"]
                    st.session_state["angel_feed"] = session.get("feedToken", "")
                    st.session_state["angel_client"] = client_code.strip()
                    st.session_state["angel_api"] = api_key.strip()
                    st.session_state["angel_login_time"] = datetime.now(IST).strftime("%d-%b-%Y %H:%M:%S IST")
                    st.success("Connected. Market-data calls are enabled; order placement is not.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Angel One connection failed: {exc}")
        st.caption("Angel One login requires client code, MPIN and TOTP. The session normally expires by midnight. Angel One has stated that its current SmartAPI access policy requires a registered static IP across API app types, including data-only access. A changing mobile-data IP may therefore prevent API access. Confirm the current requirement in your own SmartAPI dashboard before relying on this connector. This app remains read-only; no order API is enabled.")
        return

    api_key = st.session_state["angel_api"]
    client_code = st.session_state["angel_client"]
    jwt = st.session_state["angel_jwt"]
    feed_token = st.session_state.get("angel_feed", "")

    render_angel_stream_controls(api_key, client_code, jwt, feed_token)

    live_tabs = st.tabs(["F&O contracts & expiry", "Option chain snapshot", "PCR & OI buildup"])
    with live_tabs[0]:
        if st.button("Refresh Angel One contract master", key="angel_master_refresh"):
            angel_instrument_master.clear()
        try:
            master = angel_instrument_master()
            fo = master[master["exch_seg"].astype(str).str.lower().isin(["nfo"])].copy()
            fo["expiry_dt"] = pd.to_datetime(fo["expiry"], format="%d%b%Y", errors="coerce")
            fo["strike_num"] = pd.to_numeric(fo["strike"], errors="coerce") / 100.0
            fo["lotsize_num"] = pd.to_numeric(fo["lotsize"], errors="coerce")
            fo = fo[fo["instrumenttype"].astype(str).str.upper().isin(["OPTIDX", "OPTSTK", "FUTIDX", "FUTSTK"])]
            fo = fo[fo["expiry_dt"].notna()]
            st.metric("NFO contracts in master", f"{len(fo):,}")
            st.caption(f"Master retrieved from Angel One. Generated daily by the broker; its last_price field is not live. Retrieved: {datetime.now(IST).strftime('%d-%b-%Y %H:%M:%S IST')}.")
            underlyings = sorted(fo["name"].dropna().astype(str).unique().tolist())
            selected_underlying = st.selectbox("Underlying", underlyings, index=underlyings.index("NIFTY") if "NIFTY" in underlyings else 0, key="angel_underlying")
            contracts = fo[fo["name"].astype(str) == selected_underlying]
            expiries = sorted(contracts["expiry_dt"].dropna().dt.date.unique().tolist())
            if expiries:
                st.write("**Available expiry dates**")
                st.dataframe(pd.DataFrame({"Expiry": expiries}), use_container_width=True, hide_index=True)
            futures = contracts[contracts["instrumenttype"].astype(str).str.upper().isin(["FUTIDX", "FUTSTK"])]
            if not futures.empty:
                st.write("**Futures contracts**")
                st.dataframe(futures[["symbol", "token", "expiry", "lotsize", "tick_size"]].sort_values("expiry"), use_container_width=True, hide_index=True)
            st.session_state["angel_master_df"] = fo
        except Exception as exc:
            st.error(f"Could not load Angel One contract master: {exc}")
            st.caption("Contract master download may be temporarily unavailable. No stale contract data will be presented as current.")
    with live_tabs[1]:
        master = st.session_state.get("angel_master_df")
        if master is None:
            st.info("Load the contract master in the first tab, then return here.")
        else:
            underlyings = sorted(master["name"].dropna().astype(str).unique().tolist())
            underlying = st.selectbox("Underlying for option chain", underlyings, index=underlyings.index("NIFTY") if "NIFTY" in underlyings else 0, key="angel_chain_underlying")
            subset = master[(master["name"].astype(str) == underlying) & master["instrumenttype"].astype(str).str.upper().isin(["OPTIDX", "OPTSTK"])].copy()
            expiry_values = sorted(subset["expiry_dt"].dropna().dt.date.unique().tolist())
            if expiry_values:
                expiry = st.selectbox("Expiry", expiry_values, key="angel_chain_expiry")
                expiry_contracts = subset[subset["expiry_dt"].dt.date == expiry].copy()
                strikes = sorted(expiry_contracts["strike_num"].dropna().unique().tolist())
                if strikes:
                    center = st.number_input("Center strike (select near ATM)", min_value=float(min(strikes)), max_value=float(max(strikes)), value=float(strikes[len(strikes)//2]), step=float(max(1, strikes[1]-strikes[0])) if len(strikes)>1 else 1.0, key="angel_chain_center")
                    width = st.selectbox("Strikes each side", [5, 10, 15, 20], index=1, key="angel_chain_width")
                    nearest = sorted(strikes, key=lambda x: abs(x-center))[:(2*width+1)]
                    chosen = expiry_contracts[expiry_contracts["strike_num"].isin(nearest)].copy()
                    st.caption("Add the selected CE/PE contracts to the read-only NFO WebSocket stream.")
                    if st.button("Stream selected CE/PE option prices", key="angel_stream_options"):
                        manager = st.session_state.get("angel_stream_manager")
                        option_tokens = chosen["token"].dropna().astype(str).str.strip().tolist()
                        option_tokens = [token for token in dict.fromkeys(option_tokens) if token.isdigit()]
                        if manager is None or not manager.snapshot().get("thread_alive"):
                            st.warning("Start the Angel One index stream above before adding option subscriptions.")
                        elif not option_tokens:
                            st.warning("No valid option tokens were found in the selected contracts.")
                        else:
                            try:
                                sent = manager.subscribe([{"exchangeType": 2, "tokens": option_tokens}])
                                if sent:
                                    st.success(f"Subscription request sent for {len(option_tokens)} NFO option contracts.")
                                    st.session_state["angel_stream_option_tokens"] = option_tokens
                                else:
                                    st.warning("The WebSocket is not connected yet. Wait for connection and retry.")
                            except Exception as exc:
                                st.error(f"Option subscription rejected ({type(exc).__name__}).")
                    manager = st.session_state.get("angel_stream_manager")
                    if manager is not None:
                        stream_ticks = manager.snapshot().get("ticks", [])
                        selected_tokens = set(st.session_state.get("angel_stream_option_tokens", []))
                        option_ticks = [tick for tick in stream_ticks if int(tick.get("exchange_type", 0)) == 2 and str(tick.get("instrument_token", "")) in selected_tokens]
                        if option_ticks:
                            tick_rows = []
                            for tick in option_ticks:
                                freshness, age = classify_tick_freshness(tick)
                                tick_rows.append({"Token": tick["instrument_token"], "LTP (INR)": tick["ltp"], "Exchange time": tick["exchange_timestamp"], "Age (sec)": round(age, 1) if age is not None else None, "Freshness": freshness, "Volume": tick.get("volume_trade_for_day"), "OI": tick.get("open_interest")})
                            st.markdown("##### NFO WebSocket prices")
                            st.dataframe(pd.DataFrame(tick_rows), use_container_width=True, hide_index=True)
                            if not any(row["Freshness"] == "FRESH" for row in tick_rows):
                                st.warning("No fresh option ticks. Do not use these prices for a paper entry.")
                        elif selected_tokens:
                            st.info("Waiting for the first option tick. The subscription may take a few seconds.")
                    if st.button("Fetch live option-chain snapshot", key="angel_fetch_chain"):
                        try:
                            quotes = angel_full_quotes(chosen["token"].astype(str).tolist(), api_key, client_code, jwt)
                            qdf = pd.DataFrame(quotes)
                            if qdf.empty:
                                st.warning("Angel One returned no quotes for the selected contracts.")
                            else:
                                qdf["symbolToken"] = qdf["symbolToken"].astype(str)
                                joined = chosen.merge(qdf, left_on="token", right_on="symbolToken", how="left")
                                joined["option_type"] = joined["symbol"].astype(str).str[-2:]
                                display = joined[["token", "strike_num", "option_type", "symbol", "lotsize", "ltp", "opnInterest", "tradeVolume", "close", "exchFeedTime"]].rename(columns={
                                    "token":"Token", "strike_num":"Strike", "option_type":"Type", "symbol":"Trading symbol",
                                    "lotsize":"Lot size", "ltp":"LTP", "opnInterest":"OI",
                                    "tradeVolume":"Volume", "close":"Previous close", "exchFeedTime":"Exchange feed time"
                                })
                                st.session_state["angel_last_chain"] = display
                                st.session_state["angel_last_chain_raw"] = joined
                                # Refresh marks for open paper positions linked to a contract token.
                                if "fno_paper" in st.session_state:
                                    latest_by_token = {str(row.get("Token")): float(row.get("LTP") or 0) for _, row in display.iterrows()}
                                    for position in st.session_state["fno_paper"]:
                                        token = str(position.get("Token", ""))
                                        if token in latest_by_token and latest_by_token[token] > 0:
                                            position["Mark"] = latest_by_token[token]
                                            sign = 1 if position.get("Side") == "BUY" else -1
                                            position["Unrealised P&L"] = (position["Mark"] - position["Entry"]) * int(position["Lot size"]) * int(position["Lots"]) * sign
                        except Exception as exc:
                            st.error(f"Option-chain snapshot failed: {exc}")
                    if "angel_last_chain" in st.session_state:
                        display = st.session_state["angel_last_chain"]
                        st.dataframe(display.sort_values(["Strike","Type"]), use_container_width=True, hide_index=True)
                        ce_oi = pd.to_numeric(display.loc[display["Type"]=="CE","OI"], errors="coerce").fillna(0).sum()
                        pe_oi = pd.to_numeric(display.loc[display["Type"]=="PE","OI"], errors="coerce").fillna(0).sum()
                        pcr = pe_oi / ce_oi if ce_oi else float("nan")
                        m1,m2,m3 = st.columns(3)
                        m1.metric("Displayed Call OI", f"{ce_oi:,.0f}")
                        m2.metric("Displayed Put OI", f"{pe_oi:,.0f}")
                        m3.metric("Displayed-range PCR", f"{pcr:.3f}" if math.isfinite(pcr) else "—")
                        st.download_button("Download live snapshot CSV", display.to_csv(index=False), "angelone_option_chain_snapshot.csv", "text/csv")
                        ce_rows = display[display["Type"] == "CE"].copy()
                        pe_rows = display[display["Type"] == "PE"].copy()
                        if not ce_rows.empty and not pe_rows.empty:
                            call_wall = ce_rows.loc[pd.to_numeric(ce_rows["OI"], errors="coerce").fillna(0).idxmax()]
                            put_wall = pe_rows.loc[pd.to_numeric(pe_rows["OI"], errors="coerce").fillna(0).idxmax()]
                            sr1, sr2 = st.columns(2)
                            sr1.metric("Highest displayed Call OI strike", f"{float(call_wall['Strike']):,.2f}")
                            sr2.metric("Highest displayed Put OI strike", f"{float(put_wall['Strike']):,.2f}")
                            st.caption("These are OI concentration reference points within the displayed strikes only, not guaranteed resistance/support levels.")
                        st.markdown("##### Create a paper trade from this snapshot")
                        tradable = display[pd.to_numeric(display["LTP"], errors="coerce").fillna(0) > 0].copy()
                        if not tradable.empty:
                            with st.form("angel_live_paper_form"):
                                chosen_symbol = st.selectbox("Contract", tradable["Trading symbol"].astype(str).tolist())
                                paper_side_live = st.selectbox("Paper side", ["BUY", "SELL"])
                                paper_lots_live = st.number_input("Lots", min_value=1, max_value=100, value=1, key="angel_paper_lots")
                                submit_live_paper = st.form_submit_button("Add to F&O paper book")
                            if submit_live_paper:
                                chosen_row = tradable[tradable["Trading symbol"].astype(str) == chosen_symbol].iloc[0]
                                entry_px = float(chosen_row["LTP"])
                                lot_sz = int(float(chosen_row["Lot size"]))
                                st.session_state.setdefault("fno_paper", []).append({
                                    "Symbol": underlying, "Instrument": str(chosen_row["Type"]),
                                    "Side": paper_side_live, "Strike": float(chosen_row["Strike"]),
                                    "Expiry": expiry.strftime("%d-%b-%Y"), "Entry": entry_px,
                                    "Mark": entry_px, "Lot size": lot_sz, "Lots": int(paper_lots_live),
                                    "Token": str(chosen_row["Token"]), "Trading symbol": chosen_symbol,
                                    "Unrealised P&L": 0.0,
                                })
                                st.success("Paper position added using the displayed Angel One snapshot price.")
                        st.caption("Snapshot assembled from the daily instrument master plus Angel One FULL quote requests. PCR above covers only the selected strikes. Refresh quotes to update linked paper-position marks; this is not a continuous WebSocket stream.")
                    st.markdown("##### Angel One IV and Greeks")
                    greek_expiry = expiry.strftime("%d%b%Y").upper()
                    if st.button("Fetch broker IV & Greeks", key="angel_fetch_greeks"):
                        try:
                            greeks_data = angel_post(
                                "/rest/secure/angelbroking/marketData/v1/optionGreek",
                                {"name": underlying, "expirydate": greek_expiry},
                                api_key, client_code, jwt,
                            )
                            gdf = pd.DataFrame(greeks_data)
                            if not gdf.empty:
                                st.session_state["angel_greeks"] = gdf
                            else:
                                st.warning("Angel One returned no Greeks for this underlying/expiry.")
                        except Exception as exc:
                            st.error(f"Greeks request failed: {exc}")
                    if "angel_greeks" in st.session_state:
                        st.dataframe(st.session_state["angel_greeks"], use_container_width=True, hide_index=True)
            else:
                st.info("No option expiries were found for this underlying in the downloaded master.")
    with live_tabs[2]:
        col_a, col_b = st.columns(2)
        with col_a:
            if st.button("Fetch broker PCR", key="angel_fetch_pcr"):
                try:
                    pcr_rows = angel_get("/rest/secure/angelbroking/marketData/v1/putCallRatio", api_key, client_code, jwt)
                    st.session_state["angel_pcr"] = pd.DataFrame(pcr_rows)
                except Exception as exc:
                    st.error(f"PCR request failed: {exc}")
            if "angel_pcr" in st.session_state:
                st.dataframe(st.session_state["angel_pcr"], use_container_width=True, hide_index=True)
        with col_b:
            expiry_type = st.selectbox("Expiry bucket", ["NEAR", "NEXT", "FAR"], key="angel_oi_expiry")
            buildup_type = st.selectbox("OI buildup type", ["Long Built Up", "Short Built Up", "Short Covering", "Long Unwinding"], key="angel_oi_type")
            if st.button("Fetch OI buildup", key="angel_fetch_oi"):
                try:
                    oi_rows = angel_post(
                        "/rest/secure/angelbroking/marketData/v1/OIBuildup",
                        {"expirytype": expiry_type, "datatype": buildup_type},
                        api_key, client_code, jwt,
                    )
                    st.session_state["angel_oi"] = pd.DataFrame(oi_rows)
                except Exception as exc:
                    st.error(f"OI buildup request failed: {exc}")
            if "angel_oi" in st.session_state:
                st.dataframe(st.session_state["angel_oi"], use_container_width=True, hide_index=True)

@st.fragment(run_every="15s")
def page_fno():
    render_yahoo_live_quotes()
    st.caption("Yahoo Finance is the free underlying/index reference feed. It does not provide a dependable complete NSE F&O option chain through yfinance; option premiums/OI still require a timestamped import or manual snapshot.")
    st.subheader("F&O Desk — Futures and Options")
    st.warning("Research and paper trading only. Quotes entered here are user-supplied unless explicitly labelled as Yahoo Finance data. No live order placement.")
    futures_tab, chain_tab, strategy_tab, paper_tab, angel_tab, auto_tab = st.tabs(
        ["Futures", "Option chain & Greeks", "Strategy payoff", "F&O paper book", "Angel One Live Data", "Angel One Auto Paper"])

    with auto_tab:
        st.caption("Angel One quote-backed local paper engine. It requires an active read-only Angel One session; it does not place broker orders. For MegaBull option LTPs, 1,000-scenario ranking and the virtual order monitor, use AI Scenario Lab.")
        page_auto_fno(load_data, angel_instrument_master, angel_full_quotes)

    with angel_tab:
        page_angel_live()

    with futures_tab:
        st.markdown("#### Futures contract calculator")
        f1, f2, f3 = st.columns(3)
        with f1:
            fut_symbol = st.text_input("Underlying / contract", "NIFTY", key="fno_fut_symbol").upper()
            fut_side = st.selectbox("Position", ["LONG", "SHORT"], key="fno_fut_side")
            fut_lots = st.number_input("Number of lots", 1, 1000, 1, key="fno_fut_lots")
        with f2:
            fut_entry = st.number_input("Entry price", min_value=0.0, value=25000.0, step=0.05, key="fno_fut_entry")
            fut_now = st.number_input("Current / exit mark", min_value=0.0, value=25000.0, step=0.05, key="fno_fut_now")
            fut_lot = st.number_input("Units per lot", min_value=1, value=65, step=1, key="fno_fut_lot")
        with f3:
            fut_stop = st.number_input("Stop price", min_value=0.0, value=24900.0, step=0.05, key="fno_fut_stop")
            fut_target = st.number_input("Target price", min_value=0.0, value=25200.0, step=0.05, key="fno_fut_target")
            margin_lot = st.number_input("Estimated margin per lot (₹)", min_value=0.0, value=0.0, step=1000.0, key="fno_margin_lot")
        units = int(fut_lots * fut_lot)
        direction = 1 if fut_side == "LONG" else -1
        pnl = (fut_now - fut_entry) * units * direction
        risk = abs(fut_entry - fut_stop) * units
        reward = abs(fut_target - fut_entry) * units
        a, b, c, d = st.columns(4)
        a.metric("Position units", f"{units:,}")
        b.metric("Unrealised P&L", money(pnl), help="Before brokerage, taxes and slippage.")
        c.metric("Loss at stop", money(risk))
        d.metric("Reward / risk", f"{reward / risk:.2f}R" if risk > 0 else "—")
        st.write(f"**Notional exposure:** {money(fut_entry * units)}")
        st.write(f"**User-entered margin estimate:** {money(margin_lot * fut_lots)}")
        st.caption("Lot size and margin are editable because exchange contract specifications and broker margin requirements change. Verify the current contract lot size, expiry, tick size and margin with the exchange/broker before relying on this calculation.")

    with chain_tab:
        st.markdown("#### Manual option-chain snapshot")
        st.caption("Enter or paste values from a trusted source. This table does not fetch an NSE option chain.")
        chain_seed = pd.DataFrame([
            {"Strike": 25000.0, "CE LTP": 0.0, "CE OI": 0, "CE OI change": 0, "PE LTP": 0.0, "PE OI": 0, "PE OI change": 0},
            {"Strike": 25100.0, "CE LTP": 0.0, "CE OI": 0, "CE OI change": 0, "PE LTP": 0.0, "PE OI": 0, "PE OI change": 0},
            {"Strike": 25200.0, "CE LTP": 0.0, "CE OI": 0, "CE OI change": 0, "PE LTP": 0.0, "PE OI": 0, "PE OI change": 0},
        ])
        chain = st.data_editor(chain_seed, num_rows="dynamic", use_container_width=True, key="fno_chain_editor")
        if not chain.empty and {"CE OI", "PE OI"}.issubset(chain.columns):
            ce_oi = pd.to_numeric(chain["CE OI"], errors="coerce").fillna(0).sum()
            pe_oi = pd.to_numeric(chain["PE OI"], errors="coerce").fillna(0).sum()
            pcr = pe_oi / ce_oi if ce_oi else float("nan")
            x, y, z = st.columns(3)
            x.metric("Total Call OI", f"{ce_oi:,.0f}")
            y.metric("Total Put OI", f"{pe_oi:,.0f}")
            z.metric("Put / Call OI ratio", f"{pcr:.3f}" if math.isfinite(pcr) else "—")
            st.download_button("Download entered option chain", chain.to_csv(index=False), "manual_option_chain.csv", "text/csv")
        st.markdown("#### Theoretical option value and Greeks")
        g1, g2, g3 = st.columns(3)
        with g1:
            greek_spot = st.number_input("Underlying spot", min_value=0.01, value=25000.0, key="fno_greek_spot")
            greek_strike = st.number_input("Option strike", min_value=0.01, value=25000.0, key="fno_greek_strike")
        with g2:
            greek_days = st.number_input("Days to expiry", min_value=1, max_value=730, value=7, key="fno_greek_days")
            greek_iv = st.number_input("Implied volatility (%)", min_value=0.1, max_value=500.0, value=15.0, key="fno_greek_iv")
        with g3:
            greek_type = st.selectbox("Option type", ["CE", "PE"], key="fno_greek_type")
            greek_rate = st.number_input("Risk-free rate (%)", min_value=0.0, max_value=30.0, value=6.5, key="fno_greek_rate")
        greeks = black_scholes(greek_spot, greek_strike, int(greek_days), greek_rate, greek_iv, greek_type)
        if greeks:
            gx = st.columns(5)
            for col, (label, value) in zip(gx, greeks.items()):
                col.metric(label, f"{value:.4f}")
        st.caption("Greeks are approximate European Black–Scholes estimates, assuming no dividends and constant volatility/rate. They are not exchange-published Greeks and may differ materially for Indian index options, especially near expiry.")

    with strategy_tab:
        st.markdown("#### Multi-leg expiry payoff builder")
        st.caption("Add one row per option leg. Premiums and lot sizes must be entered by you. Payoff is at expiry and excludes costs, taxes, margin and early-exercise/settlement effects.")
        if "fno_legs" not in st.session_state:
            st.session_state.fno_legs = pd.DataFrame([
                {"Action": "BUY", "Type": "CE", "Strike": 25000.0, "Premium": 100.0, "Lots": 1, "Lot size": 65}
            ])
        legs = st.data_editor(
            st.session_state.fno_legs,
            num_rows="dynamic",
            use_container_width=True,
            key="fno_legs_editor",
            column_config={
                "Action": st.column_config.SelectboxColumn("Action", options=["BUY", "SELL"]),
                "Type": st.column_config.SelectboxColumn("Type", options=["CE", "PE"]),
                "Strike": st.column_config.NumberColumn("Strike", min_value=0.01),
                "Premium": st.column_config.NumberColumn("Premium", min_value=0.0),
                "Lots": st.column_config.NumberColumn("Lots", min_value=1, step=1),
                "Lot size": st.column_config.NumberColumn("Lot size", min_value=1, step=1),
            },
        )
        st.session_state.fno_legs = legs
        valid = not legs.empty and all(c in legs.columns for c in ["Action", "Type", "Strike", "Premium", "Lots", "Lot size"])
        if valid:
            numeric = legs[["Strike", "Premium", "Lots", "Lot size"]].apply(pd.to_numeric, errors="coerce")
            valid = numeric.notna().all().all() and (numeric[["Strike", "Lot size"]] > 0).all().all() and (numeric["Premium"] >= 0).all() and (numeric["Lots"] >= 1).all()
        if valid:
            low = max(0.0, float(numeric["Strike"].min()) * 0.7)
            high = float(numeric["Strike"].max()) * 1.3
            spot_grid = np.linspace(low, high, 301)
            total = np.zeros_like(spot_grid)
            for idx, leg in legs.iterrows():
                strike = float(leg["Strike"])
                premium = float(leg["Premium"])
                multiplier = int(leg["Lots"]) * int(leg["Lot size"])
                sign = 1 if leg["Action"] == "BUY" else -1
                intrinsic = np.maximum(spot_grid - strike, 0) if leg["Type"] == "CE" else np.maximum(strike - spot_grid, 0)
                total += sign * (intrinsic - premium) * multiplier
            payoff = pd.DataFrame({"Underlying at expiry": spot_grid, "Net P&L (₹)": total})
            st.line_chart(payoff.set_index("Underlying at expiry"), height=300)
            st.metric("Best payoff in displayed range", money(float(total.max())))
            st.metric("Worst payoff in displayed range", money(float(total.min())))
            breakevens = []
            for i in range(len(total) - 1):
                if total[i] == 0:
                    breakevens.append(spot_grid[i])
                elif total[i] * total[i + 1] < 0:
                    be = spot_grid[i] - total[i] * (spot_grid[i + 1] - spot_grid[i]) / (total[i + 1] - total[i])
                    breakevens.append(be)
            st.write("**Approximate breakeven(s) in displayed range:** " + (", ".join(f"{x:,.2f}" for x in breakevens) if breakevens else "None found in this range"))
            st.download_button("Download payoff curve", payoff.to_csv(index=False), "fno_strategy_payoff.csv", "text/csv")
        else:
            st.info("Enter valid values in the strategy legs table to calculate expiry payoff.")

    with paper_tab:
        st.markdown("#### F&O paper positions")
        st.caption("Session-only simulation. Download your journal regularly; hosted session data may be lost on restart or sleep.")
        if "fno_paper" not in st.session_state:
            st.session_state.fno_paper = []
        with st.form("fno_paper_form"):
            p1, p2, p3 = st.columns(3)
            with p1:
                paper_symbol = st.text_input("Underlying / symbol", "NIFTY").upper()
                paper_instrument = st.selectbox("Instrument", ["FUT", "CE", "PE"])
                paper_side = st.selectbox("Position side", ["BUY", "SELL"])
            with p2:
                paper_strike = st.number_input("Strike (options; 0 for futures)", min_value=0.0, value=25000.0)
                paper_entry = st.number_input("Entry premium / price", min_value=0.0, value=100.0)
                paper_mark = st.number_input("Current mark", min_value=0.0, value=100.0)
            with p3:
                paper_lot = st.number_input("Lot size", min_value=1, value=65)
                paper_lots = st.number_input("Lots", min_value=1, value=1)
                paper_expiry = st.text_input("Expiry (optional)", "")
            save_position = st.form_submit_button("Add F&O paper position")
        if save_position:
            if paper_instrument == "FUT" and paper_strike != 0:
                st.warning("For a futures position, set strike to 0.")
            else:
                signed = 1 if paper_side == "BUY" else -1
                units_p = int(paper_lot * paper_lots)
                st.session_state.fno_paper.append({
                    "Symbol": paper_symbol, "Instrument": paper_instrument, "Side": paper_side,
                    "Strike": paper_strike if paper_instrument != "FUT" else None,
                    "Expiry": paper_expiry, "Entry": paper_entry, "Mark": paper_mark,
                    "Lot size": int(paper_lot), "Lots": int(paper_lots),
                    "Unrealised P&L": (paper_mark - paper_entry) * units_p * signed,
                })
                st.success("F&O paper position saved in this session.")
        if st.session_state.fno_paper:
            book = pd.DataFrame(st.session_state.fno_paper)
            st.dataframe(book, use_container_width=True, hide_index=True)
            st.metric("Total marked P&L", money(float(book["Unrealised P&L"].sum())))
            st.download_button("Download F&O paper journal", book.to_csv(index=False), "fno_paper_journal.csv", "text/csv")

def page_ai_scenario_lab():
    page_scenario_lab(load_data, research_market_snapshot, research_intraday_behavior,
                      research_market_read, angel_instrument_master, angel_full_quotes)


PAGES = {
    "Dashboard": page_dashboard,
    "Market Scanner": page_scanner,
    "F&O Desk": page_fno,
    "Entry & Exit": page_entry_exit,
    "Time Machine": page_time_machine,
    "AI Scenario Lab": page_ai_scenario_lab,
    "Risk Manager": page_risk,
    "Paper Trader": page_paper,
    "Alerts": page_alerts,
    "Market Research": page_research,
}
with st.sidebar:
    st.title("Trading Desk")
    selected = st.radio("Workspace", list(PAGES.keys()))
    st.divider()
    st.caption("NSE • India • IST")
PAGES[selected]()
