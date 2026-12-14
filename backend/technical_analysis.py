"""Pure multi-timeframe OHLCV analysis; no Streamlit or charting dependency."""
import numpy as np
import pandas as pd


def prepare_candles(df):
    if df is None or df.empty:
        return pd.DataFrame()
    x = df.copy()
    if isinstance(x.index, pd.DatetimeIndex):
        x = x.sort_index()
        x = x[~x.index.duplicated(keep="last")]
    for col in ("Open", "High", "Low", "Close", "Volume"):
        if col not in x:
            x[col] = 0.0
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna(subset=["Open", "High", "Low", "Close"])
    # Reject malformed or non-positive OHLC bars instead of allowing them to
    # contaminate indicators and downstream scenario paths.
    valid_ohlc = (
        (x[["Open", "High", "Low", "Close"]] > 0).all(axis=1)
        & (x["High"] >= x[["Open", "Low", "Close"]].max(axis=1))
        & (x["Low"] <= x[["Open", "High", "Close"]].min(axis=1))
    )
    x = x.loc[valid_ohlc].copy()
    x["Volume"] = x["Volume"].where(x["Volume"] >= 0, np.nan)
    if len(x) < 30:
        return pd.DataFrame()
    close = x["Close"]
    x["EMA 9"] = close.ewm(span=9, adjust=False).mean()
    x["EMA 21"] = close.ewm(span=21, adjust=False).mean()
    x["EMA 50"] = close.ewm(span=50, adjust=False).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    # Explicitly handle zero-loss and flat windows; otherwise a persistent
    # uptrend incorrectly becomes NaN and is later treated as neutral RSI 50.
    rsi = rsi.where(loss != 0, np.where(gain > 0, 100.0, 50.0))
    rsi = rsi.where(gain != 0, np.where(loss > 0, 0.0, 50.0))
    x["RSI 14"] = rsi
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    x["MACD"] = macd
    x["MACD signal"] = macd.ewm(span=9, adjust=False).mean()
    previous = close.shift(1)
    true_range = pd.concat([
        x["High"] - x["Low"],
        (x["High"] - previous).abs(),
        (x["Low"] - previous).abs(),
    ], axis=1).max(axis=1)
    x["ATR 14"] = true_range.rolling(14).mean()
    if isinstance(x.index, pd.DatetimeIndex):
        session_day = pd.Series(x.index.date, index=x.index)
        volume = x["Volume"].fillna(0).clip(lower=0)
        typical = (x["High"] + x["Low"] + close) / 3
        cumulative_volume = volume.groupby(session_day).cumsum()
        x["VWAP"] = (typical * volume).groupby(session_day).cumsum() / cumulative_volume.replace(0, np.nan)
    else:
        x["VWAP"] = np.nan
    return x.replace([np.inf, -np.inf], np.nan)


def _trend(frame):
    if frame.empty:
        return "Unavailable", 0
    row = frame.iloc[-2] if len(frame) > 1 else frame.iloc[-1]
    score = 0
    if row["Close"] > row["EMA 21"] > row["EMA 50"]:
        score += 2
    elif row["Close"] < row["EMA 21"] < row["EMA 50"]:
        score -= 2
    score += 1 if row["EMA 9"] > row["EMA 21"] else -1
    if pd.notna(row["MACD"]) and pd.notna(row["MACD signal"]):
        score += 1 if row["MACD"] > row["MACD signal"] else -1
    return ("Bullish" if score >= 2 else "Bearish" if score <= -2 else "Mixed / sideways"), score


def analyze_market(candles_5m, candles_15m=None, candles_60m=None):
    frames = [prepare_candles(frame) for frame in (candles_5m, candles_15m, candles_60m)]
    f5, f15, f60 = frames
    if f5.empty:
        return {"available": False, "reason": "At least 30 valid 5-minute candles are required."}
    row = f5.iloc[-2] if len(f5) > 1 else f5.iloc[-1]
    trend5, _ = _trend(f5)
    trend15, _ = _trend(f15)
    trend60, _ = _trend(f60)
    rsi = float(row["RSI 14"]) if pd.notna(row["RSI 14"]) else 50.0
    atr = float(row["ATR 14"]) if pd.notna(row["ATR 14"]) else 0.0
    close = float(row["Close"])
    atr_pct = atr / close * 100 if close else 0.0
    window = f5.iloc[-37:-1]
    support = float(window["Low"].min()) if not window.empty else float(row["Low"])
    resistance = float(window["High"].max()) if not window.empty else float(row["High"])
    vwap = float(row["VWAP"]) if pd.notna(row["VWAP"]) else None
    macd_hist = float(row["MACD"] - row["MACD signal"]) if pd.notna(row["MACD"]) and pd.notna(row["MACD signal"]) else 0.0
    aligned = trend5 == trend15 and trend5 in ("Bullish", "Bearish")
    if aligned and trend60 == trend5 and 35 < rsi < 68:
        bias, confidence = ("CE bias" if trend5 == "Bullish" else "PE bias"), "Stronger alignment"
    elif aligned and 30 < rsi < 70:
        bias, confidence = "Watchlist only", "Partial alignment"
    else:
        bias, confidence = "NO TRADE bias", "Conflicting / insufficient evidence"
    spread_pct = abs(float(row["EMA 9"] - row["EMA 21"])) / close * 100 if close else 0.0
    regime = "High intraday volatility" if atr_pct >= 0.35 else "Compression / range risk" if spread_pct < 0.035 else "Directional / normal volatility"
    reasons = [f"Timeframes: 5m {trend5}, 15m {trend15}, 60m {trend60}."]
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
    return {
        "available": True, "frame5": f5, "bias": bias, "confidence": confidence,
        "trend5": trend5, "trend15": trend15, "trend60": trend60,
        "regime": regime, "rsi": rsi, "macd_hist": macd_hist, "atr": atr,
        "atr_pct": atr_pct, "vwap": vwap, "close": close,
        "support": support, "resistance": resistance, "reasons": reasons,
    }
