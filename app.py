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

def page_fno():
    st.subheader("F&O Desk — Futures and Options")
    st.warning("Research and paper trading only. Quotes entered here are user-supplied unless explicitly labelled as Yahoo Finance data. No broker connection or live order placement.")
    futures_tab, chain_tab, strategy_tab, paper_tab = st.tabs(
        ["Futures", "Option chain & Greeks", "Strategy payoff", "F&O paper book"])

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

PAGES = {
    "Dashboard": page_dashboard,
    "Market Scanner": page_scanner,
    "F&O Desk": page_fno,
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
