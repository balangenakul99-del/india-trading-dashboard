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

from backend.unattended import validate_auto_paper_config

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
    con.execute("""CREATE TABLE IF NOT EXISTS option_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT, underlying TEXT NOT NULL,
        option_symbol TEXT NOT NULL, token TEXT NOT NULL, expiry TEXT NOT NULL,
        strike REAL NOT NULL, option_type TEXT NOT NULL, lots INTEGER NOT NULL,
        lot_size INTEGER NOT NULL, entry REAL NOT NULL, stop REAL NOT NULL,
        target REAL NOT NULL, exit REAL, gross_pnl REAL, costs REAL, net_pnl REAL,
        status TEXT NOT NULL, entry_time TEXT NOT NULL, exit_time TEXT,
        entry_bar TEXT NOT NULL, exit_reason TEXT, ema_spread REAL,
        atr_pct REAL, rsi REAL, quote_time TEXT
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
    validate_auto_paper_config(
        capital=capital, lot_size=lot_size, risk_pct=risk_pct,
        daily_loss_pct=daily_loss_pct, costs_bps=costs_bps,
    )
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
    closed = con.execute("""SELECT COALESCE(SUM(net_pnl),0) AS pnl, COUNT(*) AS n
        FROM (SELECT net_pnl,status FROM trades UNION ALL SELECT net_pnl,status FROM option_trades)
        WHERE status='CLOSED'""").fetchone()
    futures_open = con.execute("SELECT * FROM trades WHERE status='OPEN'").fetchall()
    option_open = con.execute("SELECT * FROM option_trades WHERE status='OPEN'").fetchall()
    realised = float(closed["pnl"] or 0)
    capital = float(cfg["capital"])
    futures_margin = sum(int(r["lots"]) * float(cfg["margin_per_lot"]) for r in futures_open)
    option_premium = sum(int(r["lots"]) * int(r["lot_size"]) * float(r["entry"]) for r in option_open)
    return {"capital": capital, "realised": realised, "balance": capital + realised,
            "open_count": len(futures_open)+len(option_open), "margin_used": futures_margin+option_premium,
            "closed_count": int(closed["n"])}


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
    option_history = get_option_trades()
    if not option_history.empty:
        closed = pd.concat([closed, option_history[option_history["status"]=="CLOSED"]], ignore_index=True, sort=False)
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



def _option_quote(token, quote_fetcher, api_key, client_code, jwt):
    rows = quote_fetcher([str(token)], api_key, client_code, jwt)
    if not rows:
        raise ValueError("Angel One returned no quote for this option contract.")
    row = rows[0]
    ltp = float(row.get("ltp") or 0)
    if ltp <= 0:
        raise ValueError("Option quote has no valid positive LTP.")
    quote_time = str(row.get("exchFeedTime") or "")
    parsed = pd.to_datetime(quote_time, errors="coerce")
    if pd.isna(parsed):
        raise ValueError("Angel One quote did not include a parseable exchange feed timestamp.")
    if parsed.tzinfo is None:
        parsed = parsed.tz_localize(IST)
    else:
        parsed = parsed.tz_convert(IST)
    quote_age = (pd.Timestamp.now(tz=IST) - parsed).total_seconds()
    if quote_age < -2 or quote_age > 30:
        raise ValueError("Angel One quote timestamp is future-dated or older than 30 seconds; unattended execution is blocked.")
    return ltp, quote_time


def process_option_bar(underlying, candles, master, quote_fetcher, api_key, client_code, jwt,
                       stop_pct=30.0, target_pct=50.0,
                       underlying_timestamp_verified=False,
                       trading_session_verified=False):
    """Paper-buy ATM CE on bullish cross and ATM PE on bearish cross using Angel One quotes."""
    if candles is None or candles.empty or len(candles) < 35:
        return "Waiting for sufficient 5-minute underlying candles."
    if master is None or master.empty:
        return "Load Angel One's current NFO contract master first."
    m = _metrics(candles)
    if len(m) < 3:
        return "Waiting for indicator warm-up."
    bar = m.iloc[-2]
    previous = m.iloc[-3]
    stamp = pd.Timestamp(m.index[-2])
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(IST)
    else:
        stamp = stamp.tz_convert(IST)
    now = pd.Timestamp.now(tz=IST)
    if now.weekday() >= 5 or not (datetime.strptime("09:15","%H:%M").time() <= now.time() <= datetime.strptime("15:30","%H:%M").time()):
        return "Outside regular NSE hours; option paper execution paused."
    if (now - stamp).total_seconds() > 15 * 60:
        return "Underlying data is stale; option paper execution paused."
    bar_time = str(stamp)
    cfg = get_config()
    if not cfg:
        return "Set up the paper account first."
    config_error = None
    try:
        validate_auto_paper_config(
            capital=cfg["capital"], lot_size=cfg["lot_size"],
            risk_pct=cfg["risk_pct"], daily_loss_pct=cfg["daily_loss_pct"],
            costs_bps=cfg["costs_bps"],
        )
    except ValueError as exc:
        config_error = str(exc)
    with _db() as con:
        last = con.execute("SELECT value FROM meta WHERE key=?", (f"last_option_bar_{underlying}",)).fetchone()
        new_bar = not last or last["value"] != bar_time
        if new_bar:
            con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (f"last_option_bar_{underlying}",bar_time))
        pos = con.execute("SELECT * FROM option_trades WHERE status='OPEN' ORDER BY id DESC LIMIT 1").fetchone()
        cross_up = previous["fast"] <= previous["slow"] and bar["fast"] > bar["slow"]
        cross_down = previous["fast"] >= previous["slow"] and bar["fast"] < bar["slow"]
        if pos:
            try:
                ltp, quote_time = _option_quote(pos["token"],quote_fetcher,api_key,client_code,jwt)
            except Exception as exc:
                return f"Open option held; quote unavailable, no simulated exit: {exc}"
            stop_hit = ltp <= float(pos["stop"])
            target_hit = ltp >= float(pos["target"])
            reverse = new_bar and ((pos["option_type"]=="CE" and cross_down) or (pos["option_type"]=="PE" and cross_up))
            expiry_day = str(pos["expiry"]) == now.strftime("%d%b%Y").upper()
            eod_exit = now.time() >= datetime.strptime("15:20","%H:%M").time()
            if stop_hit or target_hit or reverse or expiry_day or eod_exit:
                reason = "Premium stop" if stop_hit else ("Premium target" if target_hit else ("Expiry-day square-off" if expiry_day else ("End-of-day square-off" if eod_exit else "Underlying EMA reversal")))
                units = int(pos["lots"])*int(pos["lot_size"])
                gross = (ltp-float(pos["entry"]))*units
                costs = (ltp+float(pos["entry"]))*units*float(cfg["costs_bps"])/10000.0
                con.execute("""UPDATE option_trades SET exit=?,gross_pnl=?,costs=?,net_pnl=?,
                    status='CLOSED',exit_time=?,exit_reason=?,quote_time=? WHERE id=?""",
                    (ltp,gross,costs,gross-costs,_now(),reason,quote_time,pos["id"]))
                return f"Closed simulated {pos['option_symbol']} at ₹{ltp:.2f} ({reason})."
            return f"Holding {pos['option_symbol']}; latest option LTP ₹{ltp:.2f}."
        if not cfg["enabled"]:
            return "Automatic entries are paused; no new position will be opened."
        if config_error:
            return f"New entry blocked by account policy: {config_error}"
        if not new_bar:
            return "No new completed 5-minute signal candle."
        # Existing positions can still be managed from valid option quotes, but
        # entries require exchange-timestamped underlying bars and a verified
        # exchange session/holiday calendar. Yahoo candles do not meet this gate.
        if not underlying_timestamp_verified:
            return "Entry blocked: underlying signal candle has no verified exchange timestamp."
        if not trading_session_verified:
            return "Entry blocked: NSE trading-session/holiday status is not independently verified."
        if not (cross_up or cross_down):
            return "No EMA 9/21 crossover on the latest completed candle."
        option_type = "CE" if cross_up else "PE"
        candidates = master[
            (master["name"].astype(str).str.upper()==underlying.upper()) &
            (master["instrumenttype"].astype(str).str.upper()=="OPTIDX") &
            (master["symbol"].astype(str).str.endswith(option_type))
        ].copy()
        if candidates.empty:
            return f"No current {underlying} {option_type} contracts in Angel One master."
        candidates["expiry_dt"] = pd.to_datetime(candidates["expiry"],format="%d%b%Y",errors="coerce")
        today = now.date()
        candidates = candidates[candidates["expiry_dt"].dt.date >= today]
        if candidates.empty:
            return "No unexpired contracts available."
        expiry = candidates["expiry_dt"].min()
        candidates = candidates[candidates["expiry_dt"]==expiry].copy()
        candidates["strike_num"] = pd.to_numeric(candidates["strike"],errors="coerce")/100.0
        spot = float(bar["close"])
        candidates = candidates.dropna(subset=["strike_num"])
        if candidates.empty:
            return "Contract master has no valid strikes."
        contract = candidates.loc[(candidates["strike_num"]-spot).abs().idxmin()]
        try:
            ltp, quote_time = _option_quote(contract["token"],quote_fetcher,api_key,client_code,jwt)
        except Exception as exc:
            return f"Signal found but option quote failed; trade skipped: {exc}"
        lot_size = int(float(contract["lotsize"]))
        premium_cost = ltp*lot_size
        summary = _account_summary(con,cfg)
        if summary["open_count"] > 0:
            return "Entry blocked: an existing paper position is already open."
        risk_budget = summary["balance"]*float(cfg["risk_pct"])/100.0
        day = now.date().isoformat()
        day_pnl = con.execute("""
            SELECT COALESCE(SUM(net_pnl),0) AS p FROM (
                SELECT net_pnl, status, exit_time FROM trades
                UNION ALL
                SELECT net_pnl, status, exit_time FROM option_trades
            ) WHERE status='CLOSED' AND substr(exit_time,1,10)=?
        """,(day,)).fetchone()["p"]
        loss_limit = float(cfg["capital"])*float(cfg["daily_loss_pct"])/100.0
        if premium_cost > risk_budget or premium_cost > summary["balance"]:
            return f"Signal skipped: one lot premium ₹{premium_cost:,.2f} exceeds risk budget ₹{risk_budget:,.2f}."
        if float(day_pnl or 0) <= -loss_limit:
            return "Signal skipped: daily paper loss limit reached."
        stop = ltp*(1-stop_pct/100.0)
        target = ltp*(1+target_pct/100.0)
        con.execute("""INSERT INTO option_trades
            (underlying,option_symbol,token,expiry,strike,option_type,lots,lot_size,
             entry,stop,target,status,entry_time,entry_bar,ema_spread,atr_pct,rsi,quote_time)
            VALUES (?,?,?,?,?,?,1,?,?,?,?,'OPEN',?,?,?,?,?,?,?)""",
            (underlying,str(contract["symbol"]),str(contract["token"]),str(contract["expiry"]),
             float(contract["strike_num"]),option_type,lot_size,ltp,stop,target,_now(),bar_time,
             float(bar["spread_pct"]),float(bar["atr_pct"]),float(bar["rsi"]),quote_time))
        return f"Opened simulated BUY {contract['symbol']} at ₹{ltp:.2f}; premium at risk ₹{premium_cost:,.2f}."


def get_option_trades():
    with _db() as con:
        return pd.read_sql_query("SELECT * FROM option_trades ORDER BY id DESC",con)


def page_auto_fno(load_data, angel_instrument_master=None, angel_full_quotes=None):
    st.subheader("AI F&O Auto Paper Engine")
    st.caption("Free research mode • 5-minute EMA crossover • Angel One option premiums • simulated fills only")
    st.info("Option paper trades use Angel One SmartAPI read-only FULL quotes. No broker order endpoint is called. Connect the Angel One session in the Angel One Live Data tab first. Market-data access does not require the static IP used for API order execution; no order execution is enabled.")
    cfg = get_config()
    if cfg is None:
        cfg = {"capital": 1500.0, "lot_size": 1, "margin_per_lot": 0.0,
               "risk_pct": 0.5, "daily_loss_pct": 2.0, "costs_bps": 5.0, "enabled": 0}
    if float(cfg.get("capital", 0) or 0) > 1500.0:
        st.error("Legacy paper-account capital exceeds the ₹1,500 safety cap. The engine is forced OFF; correct the account configuration before proceeding.")
        cfg = dict(cfg)
        cfg["enabled"] = 0
        cfg["capital"] = 1500.0
    st.markdown("#### Virtual account and risk constraints")
    with st.form("auto_fno_config"):
        c1, c2, c3 = st.columns(3)
        capital = c1.number_input("Starting virtual capital (₹)", min_value=1000.0, max_value=1500.0, value=min(1500.0, max(1000.0, float(cfg["capital"]))), step=100.0)
        lot_size = c2.number_input("Verified units per lot", min_value=1, max_value=100000, value=int(cfg["lot_size"]), step=1)
        margin = c3.number_input("Legacy futures margin (not used, ₹)", min_value=0.0, value=float(cfg["margin_per_lot"]), step=5000.0)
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
    st.caption("This AI Auto Paper workspace is configured for OPTIONS BUYING only. New automatic entries remain blocked until an exchange-timestamped underlying feed and verified NSE session calendar are connected. Futures are not automatically traded here.")
    st.markdown("#### Automatic option buying")
    st.caption("Bullish EMA cross → buy nearest-ATM CE. Bearish EMA cross → buy nearest-ATM PE. One lot maximum; premium-paid risk only. This first version does not short options or automate multi-leg spreads.")
    angel_ready = bool(st.session_state.get("angel_jwt") and st.session_state.get("angel_api") and st.session_state.get("angel_client"))
    if not angel_ready:
        st.warning("Connect Angel One in the Angel One Live Data tab first. No options will be simulated without a real Angel One option quote.")
    else:
        try:
            angel_master = st.session_state.get("angel_master_df")
            if angel_master is None and angel_instrument_master:
                raw_master = angel_instrument_master()
                angel_master = raw_master[raw_master["exch_seg"].astype(str).str.lower().eq("nfo")].copy()
                angel_master["expiry_dt"] = pd.to_datetime(angel_master["expiry"],format="%d%b%Y",errors="coerce")
                st.session_state["angel_master_df"] = angel_master
            available = sorted(angel_master.loc[angel_master["instrumenttype"].astype(str).str.upper().eq("OPTIDX"),"name"].dropna().astype(str).unique()) if angel_master is not None else []
            # Only enable underlyings with an explicit Yahoo 5-minute spot mapping.
            available = [name for name in available if name in ("NIFTY", "BANKNIFTY")]
            if available:
                option_underlying = st.selectbox("Index option underlying",available,index=available.index("NIFTY") if "NIFTY" in available else 0,key="auto_option_underlying")
                option_symbol_map = {"NIFTY":"^NSEI","BANKNIFTY":"^NSEBANK"}
                if option_underlying in option_symbol_map:
                    option_candles = load_data(option_symbol_map[option_underlying],"5d","5m")
                    if cfg["enabled"] and angel_full_quotes:
                        option_status = process_option_bar(option_underlying,option_candles,angel_master,angel_full_quotes,
                            st.session_state["angel_api"],st.session_state["angel_client"],st.session_state["angel_jwt"],
                            underlying_timestamp_verified=False,
                            trading_session_verified=False)
                        st.write(f"**Options engine:** {option_status}")
                    else:
                        st.write("**Options engine:** paused or quote connector unavailable.")
                else:
                    st.warning("No verified free underlying candle mapping is configured for this index yet.")
            else:
                st.warning("No index option contracts found in Angel One's contract master.")
        except Exception as exc:
            st.error(f"Options paper engine paused safely: {exc}")
    option_trades = get_option_trades()
    if not option_trades.empty:
        st.dataframe(option_trades,use_container_width=True,hide_index=True)
        st.download_button("Download options paper ledger",option_trades.to_csv(index=False),"fno_options_paper_ledger.csv","text/csv")
    else:
        st.info("No option paper trades recorded yet.")
    st.write("**Futures automation:** Disabled — this automated workspace trades options only.")
    with _db() as con:
        summary = _account_summary(con, cfg)
        open_rows = con.execute("SELECT * FROM trades WHERE status='OPEN'").fetchall()
    a,b,c,d = st.columns(4)
    a.metric("Virtual balance", f"₹{summary['balance']:,.2f}")
    b.metric("Realised P&L", f"₹{summary['realised']:+,.2f}")
    c.metric("Open positions", str(summary["open_count"]))
    d.metric("Capital deployed", f"₹{summary['margin_used']:,.2f}")
    trades = get_option_trades()
    if not trades.empty:
        st.markdown("#### Options paper trade ledger")
        st.dataframe(trades, use_container_width=True, hide_index=True)
        st.download_button("Download complete F&O options paper ledger", trades.to_csv(index=False), "fno_auto_paper_ledger.csv", "text/csv")
    else:
        st.info("No options paper trades yet. The engine waits for Angel One market-data login and a confirmed underlying EMA crossover.")
    st.markdown("#### Learning lab")
    st.caption("The first phase records trades and outcomes. Model training is an offline research report and does not change live simulation decisions.")
    if st.button("Train / evaluate research model"):
        result, error = train_research_model(get_trades())
        if error:
            st.info(error)
        else:
            st.metric("Chronological holdout accuracy", f"{result['accuracy']*100:.1f}%")
            st.write(f"Training trades: {result['train_n']} • Holdout trades: {result['test_n']}")
            st.caption("Small-sample accuracy is unstable. This model is not connected to the strategy and cannot place orders.")
