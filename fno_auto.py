"""Free, paper-only automatic index-futures research engine.

Prices are Yahoo Finance underlying-index proxies, not exchange futures quotes.
This module never sends broker orders.
"""
import json
from contextlib import contextmanager
import math
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

IST = ZoneInfo("Asia/Kolkata")
DB_PATH = Path(__file__).with_name("fno_paper.sqlite3")
SYMBOLS = {"NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "SENSEX": "^BSESN"}


def _connect():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS config (
        id INTEGER PRIMARY KEY CHECK(id=1), capital REAL NOT NULL,
        lot_size INTEGER NOT NULL, margin_per_lot REAL NOT NULL,
        risk_pct REAL NOT NULL, daily_loss_pct REAL NOT NULL,
        costs_bps REAL NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
        side TEXT NOT NULL, lots INTEGER NOT NULL, lot_size INTEGER NOT NULL,
        entry REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL,
        exit REAL, gross_pnl REAL, costs REAL, net_pnl REAL,
        status TEXT NOT NULL, entry_time TEXT NOT NULL, exit_time TEXT,
        entry_bar TEXT NOT NULL, exit_reason TEXT, ema_spread REAL,
        atr_pct REAL, rsi REAL, created_at TEXT NOT NULL
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY, value TEXT NOT NULL
    )""")
    con.commit()
    return con


@contextmanager
def _db():
    con = _connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _now():
    return datetime.now(IST).isoformat(timespec="seconds")


def get_config():
    with _db() as con:
        row = con.execute("SELECT * FROM config WHERE id=1").fetchone()
        return dict(row) if row else None


def save_config(capital, lot_size, margin, risk_pct, daily_loss_pct, costs_bps, enabled):
    with _db() as con:
        existing = con.execute("SELECT COUNT(*) AS n FROM trades").fetchone()["n"]
        row = con.execute("SELECT * FROM config WHERE id=1").fetchone()
        if row is None:
            con.execute("""INSERT INTO config
                (id,capital,lot_size,margin_per_lot,risk_pct,daily_loss_pct,costs_bps,enabled,updated_at)
                VALUES (1,?,?,?,?,?,?,?,?)""",
                (capital, lot_size, margin, risk_pct, daily_loss_pct, costs_bps, int(enabled), _now()))
        else:
            # Changing capital after trading has begun is not allowed to rewrite account history.
            if existing and abs(float(capital) - float(row["capital"])) > 0.01:
                raise ValueError("Starting capital is locked after the first paper trade. Resetting the paper ledger is required to change it.")
            con.execute("""UPDATE config SET capital=?,lot_size=?,margin_per_lot=?,
                risk_pct=?,daily_loss_pct=?,costs_bps=?,enabled=?,updated_at=? WHERE id=1""",
                (capital, lot_size, margin, risk_pct, daily_loss_pct, costs_bps, int(enabled), _now()))
        con.commit()


def _metrics(df):
    close = pd.to_numeric(df["Close"], errors="coerce")
    high = pd.to_numeric(df["High"], errors="coerce")
    low = pd.to_numeric(df["Low"], errors="coerce")
    ema_fast = close.ewm(span=9, adjust=False).mean()
    ema_slow = close.ewm(span=21, adjust=False).mean()
    prev_close = close.shift(1)
    tr = pd.concat([(high-low), (high-prev_close).abs(), (low-prev_close).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    out = pd.DataFrame({"close": close, "fast": ema_fast, "slow": ema_slow,
                        "atr": atr, "rsi": rsi})
    out["spread_pct"] = (out["fast"] - out["slow"]) / out["close"] * 100
    out["atr_pct"] = out["atr"] / out["close"] * 100
    return out.dropna()


def _account_summary(con, cfg):
    closed = con.execute("SELECT COALESCE(SUM(net_pnl),0) AS pnl, COUNT(*) AS n FROM trades WHERE status='CLOSED'").fetchone()
    open_rows = con.execute("SELECT * FROM trades WHERE status='OPEN'").fetchall()
    realised = float(closed["pnl"] or 0)
    capital = float(cfg["capital"])
    margin_used = sum(int(r["lots"]) * float(cfg["margin_per_lot"]) for r in open_rows)
    return {"capital": capital, "realised": realised, "balance": capital + realised,
            "open_count": len(open_rows), "margin_used": margin_used, "closed_count": int(closed["n"])}


def _close_trade(con, row, exit_price, reason, cfg, bar_time):
    direction = 1 if row["side"] == "LONG" else -1
    units = int(row["lots"]) * int(row["lot_size"])
    gross = (float(exit_price) - float(row["entry"])) * units * direction
    turnover = (float(row["entry"]) + float(exit_price)) * units
    costs = turnover * float(cfg["costs_bps"]) / 10000.0
    net = gross - costs
    con.execute("""UPDATE trades SET exit=?,gross_pnl=?,costs=?,net_pnl=?,status='CLOSED',
        exit_time=?,exit_reason=? WHERE id=?""",
        (exit_price, gross, costs, net, _now(), reason, row["id"]))
    return net


def process_market_bar(symbol, candles):
    """Process only a newly completed 5-minute bar. Return a concise status."""
    if candles is None or candles.empty or len(candles) < 35:
        return "Waiting for at least 35 five-minute candles."
    m = _metrics(candles)
    if len(m) < 3:
        return "Waiting for indicator warm-up."
    # Yahoo's final candle may still be forming; use the previous completed candle.
    bar = m.iloc[-2]
    previous = m.iloc[-3]
    bar_stamp = pd.Timestamp(m.index[-2])
    if bar_stamp.tzinfo is None:
        bar_stamp = bar_stamp.tz_localize(IST)
    else:
        bar_stamp = bar_stamp.tz_convert(IST)
    now_stamp = pd.Timestamp.now(tz=IST)
    # Fail closed: never simulate from stale data or outside regular NSE hours.
    if now_stamp.weekday() >= 5 or not (datetime.strptime("09:15", "%H:%M").time() <= now_stamp.time() <= datetime.strptime("15:30", "%H:%M").time()):
        return "Outside regular NSE hours; automatic entries are paused."
    if (now_stamp - bar_stamp).total_seconds() > 15 * 60:
        return "Yahoo 5-minute data is stale; automatic entries are paused."
    bar_time = str(bar_stamp)
    cfg = get_config()
    if not cfg:
        return "Set up the paper account first."
    if not cfg["enabled"]:
        return "Automatic paper engine is paused."
    if float(cfg["margin_per_lot"]) <= 0 or int(cfg["lot_size"]) <= 0:
        return "Enter a verified current lot size and estimated margin per lot before enabling."
    with _db() as con:
        last = con.execute("SELECT value FROM meta WHERE key=?", (f"last_bar_{symbol}",)).fetchone()
        if last and last["value"] == bar_time:
            return "No new completed candle; waiting for next 5-minute bar."
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (f"last_bar_{symbol}", bar_time))
        # First manage any open position for this index.
        pos = con.execute("SELECT * FROM trades WHERE symbol=? AND status='OPEN' ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
        current = float(bar["close"])
        if pos:
            side = pos["side"]
            stop_hit = current <= float(pos["stop"]) if side == "LONG" else current >= float(pos["stop"])
            target_hit = current >= float(pos["target"]) if side == "LONG" else current <= float(pos["target"])
            reverse = (side == "LONG" and bar["fast"] < bar["slow"]) or (side == "SHORT" and bar["fast"] > bar["slow"])
            if stop_hit or target_hit or reverse:
                reason = "Stop" if stop_hit else ("Target" if target_hit else "EMA reversal")
                _close_trade(con, pos, current, reason, cfg, bar_time)
        # One open index-futures proxy position at a time; no pyramiding.
        pos = con.execute("SELECT * FROM trades WHERE status='OPEN' LIMIT 1").fetchone()
        if not pos:
            cross_up = previous["fast"] <= previous["slow"] and bar["fast"] > bar["slow"]
            cross_down = previous["fast"] >= previous["slow"] and bar["fast"] < bar["slow"]
            if cross_up or cross_down:
                side = "LONG" if cross_up else "SHORT"
                entry = current
                atr = float(bar["atr"])
                distance = max(atr * 1.5, entry * 0.001)
                stop = entry - distance if side == "LONG" else entry + distance
                target = entry + 2 * distance if side == "LONG" else entry - 2 * distance
                units = int(cfg["lot_size"])
                risk_per_lot = distance * units
                summary = _account_summary(con, cfg)
                risk_budget = summary["balance"] * float(cfg["risk_pct"]) / 100.0
                margin = float(cfg["margin_per_lot"])
                day_start = datetime.now(IST).date().isoformat()
                day_pnl = con.execute("SELECT COALESCE(SUM(net_pnl),0) AS p FROM trades WHERE status='CLOSED' AND substr(exit_time,1,10)=?", (day_start,)).fetchone()["p"]
                loss_limit = float(cfg["capital"]) * float(cfg["daily_loss_pct"]) / 100.0
                affordable = margin <= summary["balance"] and risk_per_lot <= risk_budget
                within_daily_limit = float(day_pnl or 0) > -loss_limit
                if affordable and within_daily_limit:
                    spread_pct = float(bar["spread_pct"])
                    atr_pct = float(bar["atr_pct"])
                    rsi = float(bar["rsi"])
                    con.execute("""INSERT INTO trades
                        (symbol,side,lots,lot_size,entry,stop,target,status,entry_time,entry_bar,
                         ema_spread,atr_pct,rsi,created_at)
                        VALUES (?,?,?,?,?,?,?,'OPEN',?,?,?,?,?,?)""",
                        (symbol,side,1,units,entry,stop,target,_now(),bar_time,spread_pct,atr_pct,rsi,_now()))
                    result = f"Opened simulated {side} {symbol} futures proxy at {entry:.2f}."
                else:
                    result = "Signal skipped: margin/risk budget or daily loss limit constraint."
            else:
                result = "No EMA 9/21 crossover on the latest completed candle."
        else:
            result = "Existing paper position retained; waiting for stop, target or reversal."
        con.commit()
    return result


def get_trades():
    with _db() as con:
        return pd.read_sql_query("SELECT * FROM trades ORDER BY id DESC", con)


def reset_ledger():
    with _db() as con:
        con.execute("DELETE FROM trades")
        con.execute("DELETE FROM meta")
        con.commit()


def train_research_model(trades):
    closed = trades[trades["status"] == "CLOSED"].copy()
    required = ["ema_spread", "atr_pct", "rsi", "net_pnl"]
    if len(closed) < 50 or not all(c in closed for c in required):
        return None, "Collect at least 50 closed paper trades before training. The model will not control trading."
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import accuracy_score
    data = closed[required].replace([np.inf, -np.inf], np.nan).dropna().sort_values("id")
    if len(data) < 50 or data["net_pnl"].gt(0).nunique() < 2:
        return None, "Not enough valid outcome variety to train a meaningful research model."
    X = data[["ema_spread", "atr_pct", "rsi"]].to_numpy()
    y = data["net_pnl"].gt(0).astype(int).to_numpy()
    split = max(35, int(len(data) * 0.8))
    if split >= len(data):
        split = len(data) - 10
    model = RandomForestClassifier(n_estimators=200, max_depth=4, min_samples_leaf=3,
                                   class_weight="balanced", random_state=42)
    model.fit(X[:split], y[:split])
    pred = model.predict(X[split:])
    score = accuracy_score(y[split:], pred)
    return {"model": model, "accuracy": float(score), "train_n": split,
            "test_n": len(data)-split, "features": ["EMA spread %", "ATR %", "RSI"]}, None


def page_auto_fno(load_data):
    st.subheader("AI F&O Auto Paper Engine")
    st.caption("Free research mode • 5-minute EMA crossover • index-futures proxy • simulated fills only")
    st.warning("This first automated release simulates INDEX FUTURES using Yahoo index prices as a proxy. It does not simulate options or claim to have actual futures-contract prices. Option automation remains off until a reliable, permitted option-premium feed is available.")
    cfg = get_config()
    if cfg is None:
        cfg = {"capital": 100000.0, "lot_size": 1, "margin_per_lot": 0.0,
               "risk_pct": 0.5, "daily_loss_pct": 2.0, "costs_bps": 5.0, "enabled": 0}
    st.markdown("#### Virtual account and risk constraints")
    with st.form("auto_fno_config"):
        c1, c2, c3 = st.columns(3)
        capital = c1.number_input("Starting virtual capital (₹)", min_value=1000.0, value=float(cfg["capital"]), step=10000.0)
        lot_size = c2.number_input("Verified units per lot", min_value=1, max_value=100000, value=int(cfg["lot_size"]), step=1)
        margin = c3.number_input("Estimated margin per lot (₹)", min_value=0.0, value=float(cfg["margin_per_lot"]), step=5000.0)
        c4, c5, c6 = st.columns(3)
        risk_pct = c4.number_input("Risk per trade (%)", min_value=0.1, max_value=2.0, value=float(cfg["risk_pct"]), step=0.1)
        daily_loss_pct = c5.number_input("Daily loss stop (%)", min_value=0.5, max_value=5.0, value=float(cfg["daily_loss_pct"]), step=0.5)
        costs_bps = c6.number_input("Estimated round-trip cost (bps)", min_value=0.0, max_value=100.0, value=float(cfg["costs_bps"]), step=1.0)
        enabled = st.checkbox("Enable automatic paper simulation while this page is open", value=bool(cfg["enabled"]))
        saved = st.form_submit_button("Save paper-account settings")
    if saved:
        try:
            save_config(capital, int(lot_size), margin, risk_pct, daily_loss_pct, costs_bps, enabled)
            st.success("Paper account settings saved.")
            st.rerun()
        except Exception as exc:
            st.error(str(exc))
    cfg = get_config() or cfg
    if not cfg["enabled"]:
        st.info("Engine paused. Save settings with the enable box checked to start automatic paper simulation.")
    if float(cfg["margin_per_lot"]) <= 0:
        st.info("Automatic entries are blocked until you enter a realistic margin-per-lot estimate from your broker/exchange.")
    selected = st.selectbox("Index underlying to monitor", list(SYMBOLS.keys()), key="auto_fno_symbol")
    candles = load_data(SYMBOLS[selected], "5d", "5m")
    if cfg["enabled"] and float(cfg["margin_per_lot"]) > 0:
        status = process_market_bar(selected, candles)
        st.write(f"**Engine:** {status}")
    else:
        st.write("**Engine:** not executing simulated entries.")
    with _db() as con:
        summary = _account_summary(con, cfg)
        open_rows = con.execute("SELECT * FROM trades WHERE status='OPEN'").fetchall()
    a,b,c,d = st.columns(4)
    a.metric("Virtual balance", f"₹{summary['balance']:,.2f}")
    b.metric("Realised P&L", f"₹{summary['realised']:+,.2f}")
    c.metric("Open positions", str(summary["open_count"]))
    d.metric("Margin allocated", f"₹{summary['margin_used']:,.2f}")
    trades = get_trades()
    if not trades.empty:
        st.markdown("#### Paper trade ledger")
        st.dataframe(trades, use_container_width=True, hide_index=True)
        st.download_button("Download complete F&O paper ledger", trades.to_csv(index=False), "fno_auto_paper_ledger.csv", "text/csv")
    else:
        st.info("No paper trades yet. The engine waits for a confirmed EMA crossover and valid risk/margin settings.")
    st.markdown("#### Learning lab")
    st.caption("The first phase records trades and outcomes. Model training is an offline research report and does not change live simulation decisions.")
    if st.button("Train / evaluate research model"):
        result, error = train_research_model(trades)
        if error:
            st.info(error)
        else:
            st.metric("Chronological holdout accuracy", f"{result['accuracy']*100:.1f}%")
            st.write(f"Training trades: {result['train_n']} • Holdout trades: {result['test_n']}")
            st.caption("Small-sample accuracy is unstable. This model is not connected to the strategy and cannot place orders.")
