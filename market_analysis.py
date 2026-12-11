"""Rule-based multi-timeframe technical analysis for index OHLCV data."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st


def _prepare(df):
    if df is None or df.empty:
        return pd.DataFrame()
    x = df.copy()
    for c in ["Open", "High", "Low", "Close", "Volume"]:
        if c not in x:
            x[c] = 0.0
        x[c] = pd.to_numeric(x[c], errors="coerce")
    x = x.dropna(subset=["Open", "High", "Low", "Close"])
    if len(x) < 30:
        return pd.DataFrame()
    close = x["Close"]
    x["EMA 9"] = close.ewm(span=9, adjust=False).mean()
    x["EMA 21"] = close.ewm(span=21, adjust=False).mean()
    x["EMA 50"] = close.ewm(span=50, adjust=False).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    x["RSI 14"] = 100 - 100 / (1 + rs)
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    x["MACD"] = macd
    x["MACD signal"] = macd.ewm(span=9, adjust=False).mean()
    prev = close.shift(1)
    tr = pd.concat([(x["High"]-x["Low"]), (x["High"]-prev).abs(), (x["Low"]-prev).abs()], axis=1).max(axis=1)
    x["ATR 14"] = tr.rolling(14).mean()
    if isinstance(x.index, pd.DatetimeIndex):
        day = pd.Series(x.index.date, index=x.index)
        volume = x["Volume"].fillna(0).clip(lower=0)
        typical = (x["High"] + x["Low"] + close) / 3
        cumvol = volume.groupby(day).cumsum()
        x["VWAP"] = (typical * volume).groupby(day).cumsum() / cumvol.replace(0, np.nan)
    else:
        x["VWAP"] = np.nan
    return x.replace([np.inf, -np.inf], np.nan)


def _bias(frame):
    if frame.empty:
        return "Unavailable", 0
    r = frame.iloc[-2] if len(frame) > 1 else frame.iloc[-1]
    score = 0
    if r["Close"] > r["EMA 21"] > r["EMA 50"]:
        score += 2
    elif r["Close"] < r["EMA 21"] < r["EMA 50"]:
        score -= 2
    score += 1 if r["EMA 9"] > r["EMA 21"] else -1
    if pd.notna(r["MACD"]) and pd.notna(r["MACD signal"]):
        score += 1 if r["MACD"] > r["MACD signal"] else -1
    return ("Bullish" if score >= 2 else "Bearish" if score <= -2 else "Mixed / sideways"), score


def analyze_market(candles_5m, candles_15m=None, candles_60m=None):
    f5, f15, f60 = [_prepare(x) for x in (candles_5m, candles_15m, candles_60m)]
    if f5.empty:
        return {"available": False, "reason": "At least 30 valid 5-minute candles are required."}
    r = f5.iloc[-2] if len(f5) > 1 else f5.iloc[-1]
    b5, s5 = _bias(f5)
    b15, s15 = _bias(f15)
    b60, s60 = _bias(f60)
    rsi = float(r["RSI 14"]) if pd.notna(r["RSI 14"]) else 50.0
    atr = float(r["ATR 14"]) if pd.notna(r["ATR 14"]) else 0.0
    close = float(r["Close"])
    atr_pct = atr / close * 100 if close else 0.0
    support = float(f5.iloc[-37:-1]["Low"].min())
    resistance = float(f5.iloc[-37:-1]["High"].max())
    vwap = float(r["VWAP"]) if pd.notna(r["VWAP"]) else None
    macd_hist = float(r["MACD"] - r["MACD signal"]) if pd.notna(r["MACD"]) and pd.notna(r["MACD signal"]) else 0.0
    aligned = b5 == b15 and b5 in ("Bullish", "Bearish")
    if aligned and b60 == b5 and 35 < rsi < 68:
        bias, confidence = ("CE bias" if b5 == "Bullish" else "PE bias"), "Stronger alignment"
    elif aligned and 30 < rsi < 70:
        bias, confidence = "Watchlist only", "Partial alignment"
    else:
        bias, confidence = "NO TRADE bias", "Conflicting / insufficient evidence"
    spread_pct = abs(float(r["EMA 9"] - r["EMA 21"])) / close * 100 if close else 0
    regime = "High intraday volatility" if atr_pct >= 0.35 else "Compression / range risk" if spread_pct < 0.035 else "Directional / normal volatility"
    reasons = [f"Timeframes: 5m {b5}, 15m {b15}, 60m {b60}."]
    reasons.append("Price is above session VWAP." if vwap is not None and close > vwap else "Price is below session VWAP." if vwap is not None else "VWAP unavailable because volume is missing.")
    reasons.append("MACD momentum is positive." if macd_hist > 0 else "MACD momentum is negative.")
    if rsi >= 70:
        reasons.append("RSI is overbought; avoid chasing fresh CE entries.")
    elif rsi <= 30:
        reasons.append("RSI is oversold; avoid chasing fresh PE entries.")
    else:
        reasons.append("RSI is outside neither extreme zone.")
    if bias == "NO TRADE bias":
        reasons.append("Conflicting evidence: preserve capital rather than force a trade.")
    return {"available": True, "frame5": f5, "bias": bias, "confidence": confidence,
        "trend5": b5, "trend15": b15, "trend60": b60, "regime": regime, "rsi": rsi,
        "macd_hist": macd_hist, "atr": atr, "atr_pct": atr_pct, "vwap": vwap,
        "close": close, "support": support, "resistance": resistance, "reasons": reasons}


def render_market_analysis(result):
    st.markdown("#### Technical Analysis & Market Reasoning")
    if not result or not result.get("available"):
        st.info((result or {}).get("reason", "Technical analysis unavailable."))
        return
    a, b, c, d = st.columns(4)
    a.metric("5m / 15m / 60m", f"{result['trend5']} / {result['trend15']} / {result['trend60']}")
    b.metric("Directional assessment", result["bias"])
    c.metric("RSI 14", f"{result['rsi']:.1f}")
    d.metric("Market regime", result["regime"])
    e, f, g = st.columns(3)
    e.metric("VWAP", f"{result['vwap']:,.2f}" if result["vwap"] is not None else "Unavailable")
    f.metric("ATR 14", f"{result['atr']:,.2f} ({result['atr_pct']:.3f}%)")
    g.metric("Support / resistance", f"{result['support']:,.2f} / {result['resistance']:,.2f}")
    st.caption(f"Assessment: {result['confidence']}. MACD histogram: {result['macd_hist']:.3f}.")
    for reason in result["reasons"]:
        st.write("• " + reason)
    frame = result["frame5"].tail(72)
    fig = go.Figure()
    fig.add_trace(go.Candlestick(x=frame.index, open=frame["Open"], high=frame["High"], low=frame["Low"], close=frame["Close"], name="5m candles"))
    for col in ["EMA 9", "EMA 21", "EMA 50", "VWAP"]:
        if frame[col].notna().any():
            fig.add_trace(go.Scatter(x=frame.index, y=frame[col], mode="lines", name=col, line={"width": 1.5}))
    fig.add_hline(y=result["support"], line_dash="dot", annotation_text="Recent support zone")
    fig.add_hline(y=result["resistance"], line_dash="dot", annotation_text="Recent resistance zone")
    fig.update_layout(height=460, template="plotly_dark", margin={"l": 8, "r": 8, "t": 28, "b": 8}, xaxis_rangeslider_visible=False, hovermode="x unified")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.caption("Rule-based OHLCV analysis, not visual chart recognition. Support/resistance are recent-window extrema; indicators are not predictive guarantees.")
