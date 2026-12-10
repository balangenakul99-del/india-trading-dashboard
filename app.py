import math
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
st.set_page_config(page_title="India Trading Desk", page_icon="📈", layout="wide")

st.title("🇮🇳 India Trading Desk")
st.caption("NSE research • opening-range setups • risk controls • backtesting • paper trading")
st.warning("Research and simulation only. No broker connection or live order placement. Yahoo Finance data may be delayed, incomplete or rate-limited.")

INDEXES = {"NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "SENSEX": "^BSESN"}

def ticker_for(symbol):
    s = symbol.strip().upper()
    if s in INDEXES:
        return INDEXES[s]
    if s.startswith("^") or "." in s:
        return s
    return s + ".NS"

@st.cache_data(ttl=90, show_spinner=False)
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

def page_dashboard():
    st.subheader("Market overview")
    cols = st.columns(3)
    for col, name in zip(cols, INDEXES):
        d = load_data(name, "5d", "1d")
        with col:
            st.metric(name, f"{d.Close.iloc[-1]:,.2f}" if not d.empty else "Unavailable",
                      f"{(d.Close.iloc[-1]/d.Close.iloc[-2]-1)*100:+.2f}%" if len(d) > 1 else None)
    st.markdown("### Watch a symbol")
    symbol = st.text_input("NSE symbol", "RELIANCE", key="dash_symbol")
    d = load_data(symbol, "5d", "5m")
    if d.empty:
        st.info("No data returned. Check the symbol or try again later.")
    else:
        st.line_chart(d.Close, height=300)
        st.caption(f"Latest Yahoo Finance candle: {d.index[-1].strftime('%d %b %Y, %I:%M %p IST')}")

def page_scanner():
    st.subheader("Opening-range scanner")
    raw = st.text_input("NSE symbols (comma-separated)", "RELIANCE, HDFCBANK, ICICIBANK, INFY, TCS")
    minutes = st.selectbox("Opening range", [15, 30], index=0)
    if st.button("Scan now", type="primary"):
        rows = []
        for symbol in [x.strip().upper() for x in raw.split(",") if x.strip()]:
            d = load_data(symbol, "5d", "5m")
            result = orb_signal(d, minutes)
            if result is None:
                rows.append({"Symbol": symbol, "Status": "Insufficient opening-range data"})
            else:
                rows.append({"Symbol": symbol, "Status": result["status"],
                             "OR High": round(result["high"], 2), "OR Low": round(result["low"], 2),
                             "Last Close": round(result.get("last_close", float("nan")), 2)})
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    st.caption("This is a watchlist scanner, not a full NSE-wide scan. A signal requires a completed 5-minute candle closing above the opening-range high.")

def page_entry_exit():
    st.subheader("Entry & exit planner")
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
    st.caption("Long-only illustration. The default stop and target are planning rules, not a recommendation. Confirm liquidity, slippage and risk before any trade.")

def page_risk():
    st.subheader("Position sizing & risk")
    c1, c2 = st.columns(2)
    capital = c1.number_input("Trading capital (₹)", min_value=0.0, value=200000.0, step=10000.0)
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
    st.caption("This calculator does not include brokerage, taxes, slippage, lot sizes or portfolio correlation. Apply your own daily loss cap.")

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
    st.subheader("Paper trader")
    st.caption("Manual simulation only. Trades are held in this browser session and may be lost when the hosted app sleeps or restarts.")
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
                "Target": target, "Qty": int(qty), "Status": "OPEN", "Exit": None})
            st.success("Paper trade added.")
    if st.session_state.paper_trades:
        for i, trade in enumerate(st.session_state.paper_trades):
            with st.expander(f"{trade['Symbol']} — {trade['Status']}"):
                st.write(trade)
                if trade["Status"] == "OPEN":
                    d = load_data(trade["Symbol"], "1d", "1m")
                    quote = float(d.Close.iloc[-1]) if not d.empty else None
                    if quote is not None:
                        st.metric("Latest available price", f"₹{quote:.2f}",
                                  f"{(quote-trade['Entry'])*trade['Qty']:+,.2f} unrealised P/L")
                    if st.button("Close at latest available price", key=f"close_{i}"):
                        if quote is not None:
                            st.session_state.paper_trades[i]["Status"] = "CLOSED"
                            st.session_state.paper_trades[i]["Exit"] = quote
                            st.rerun()
        st.download_button("Download paper journal CSV",
            pd.DataFrame(st.session_state.paper_trades).to_csv(index=False),
            "paper_journal.csv", "text/csv")

def page_alerts():
    st.subheader("Price alert checker")
    symbol = st.text_input("Symbol", "RELIANCE", key="alert_symbol")
    level = st.number_input("Alert price (₹)", min_value=0.0, value=1000.0)
    direction = st.radio("Alert when price is", ["Above or equal to", "Below or equal to"], horizontal=True)
    if st.button("Check alert now"):
        d = load_data(symbol, "1d", "1m")
        if d.empty:
            st.warning("No quote available.")
        else:
            price = float(d.Close.iloc[-1])
            st.metric("Latest available price", f"₹{price:.2f}")
            hit = price >= level if direction.startswith("Above") else price <= level
            st.success("Condition met.") if hit else st.info("Condition not met.")
    st.caption("This checks only when you press the button. It does not run continuously or send push notifications.")

def page_research():
    st.subheader("Market research workspace")
    st.write("Use this checklist to structure a market or stock thesis. This page does not claim to provide an automated live news feed.")
    symbol = st.text_input("Index / sector / stock", "NIFTY 50", key="research_symbol")
    st.markdown("#### Research checklist")
    for item in ["What moved price today? Separate confirmed facts from commentary.",
                 "Check Nifty/Sensex breadth and sector participation.",
                 "Review FII/DII flows, USD/INR, crude oil and global cues where relevant.",
                 "Check RBI, government, regulatory and company announcements.",
                 "List bullish and bearish scenarios with evidence and invalidation levels.",
                 "Record source links and publication dates. Avoid treating a scenario as a prediction."]:
        st.checkbox(item, key="research_" + str(abs(hash(item))))
    notes = st.text_area("Thesis notes", height=160, placeholder=f"Research notes for {symbol}…")
    st.download_button("Download notes", notes, "research_notes.txt", "text/plain")

PAGES = {
    "Dashboard": page_dashboard,
    "Market Scanner": page_scanner,
    "Entry & Exit": page_entry_exit,
    "Time Machine": page_time_machine,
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
