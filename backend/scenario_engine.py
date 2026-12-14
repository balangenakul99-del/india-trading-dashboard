"""UI-independent scenario generation and indicator projection."""
import math
import numpy as np
import pandas as pd


def research_bias(market=None, nifty=None, bank=None, read=None):
    score, evidence = 0.0, []
    if nifty:
        trend = str(nifty.get("Trend", ""))
        if trend == "Intraday uptrend":
            score += 0.18
            evidence.append("NIFTY intraday EMA structure is positive")
        elif trend == "Intraday downtrend":
            score -= 0.18
            evidence.append("NIFTY intraday EMA structure is negative")
        momentum = str(nifty.get("Momentum", ""))
        if "improving" in momentum:
            score += 0.08
        elif "weakening" in momentum:
            score -= 0.08
    if bank and nifty:
        relative = float(bank.get("Session change %", 0)) - float(nifty.get("Session change %", 0))
        score += float(np.clip(relative / 1.5, -0.12, 0.12))
        if abs(relative) >= 0.25:
            evidence.append("Bank Nifty relative strength/weakness is included")
    if read and read.get("breadth_pct") is not None:
        breadth = float(read["breadth_pct"])
        score += float(np.clip((breadth - 50.0) / 50.0, -0.18, 0.18))
        evidence.append(f"Tracked-sector breadth is {breadth:.0f}%")
    if market is not None and not market.empty and {"Instrument", "Change %"}.issubset(market.columns):
        vix = market[market["Instrument"] == "INDIA VIX"]
        if not vix.empty:
            change = float(vix["Change %"].iloc[0])
            if change >= 5:
                evidence.append("India VIX is rising sharply; volatility is widened")
            elif change <= -5:
                evidence.append("India VIX is falling sharply")
    return float(np.clip(score, -0.35, 0.35)), evidence


def generate_paths(candles, market=None, nifty=None, bank=None, read=None,
                   scenario_count=1000, horizon_bars=12, seed=20261211,
                   progress_callback=None, spot_override=None):
    if candles is None or candles.empty or "Close" not in candles:
        raise ValueError("No historical candle data is available.")
    try:
        scenario_count = int(scenario_count)
        horizon_bars = int(horizon_bars)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Scenario count and horizon must be whole numbers.") from exc
    if scenario_count < 1 or scenario_count > 10000:
        raise ValueError("Scenario count must be between 1 and 10,000.")
    if horizon_bars < 1 or horizon_bars > 78:
        raise ValueError("Five-minute scenario horizon must be between 1 and 78 bars.")
    close = pd.to_numeric(candles["Close"], errors="coerce").dropna()
    if len(close) < 40:
        raise ValueError("At least 40 valid historical closes are required.")
    returns = np.log(close / close.shift(1)).replace([np.inf, -np.inf], np.nan).dropna().to_numpy()
    returns = returns[-min(len(returns), 500):]
    if len(returns) < 30:
        raise ValueError("Not enough valid historical returns to simulate.")
    spot = float(spot_override) if spot_override is not None else float(close.iloc[-1])
    if not np.isfinite(spot) or spot <= 0:
        raise ValueError("Spot price must be a positive finite number.")
    bias, evidence = research_bias(market, nifty, bank, read)
    drift = float(np.median(returns))
    volatility = float(np.std(returns, ddof=1))
    if not np.isfinite(volatility) or volatility <= 0:
        raise ValueError("Historical volatility is not usable.")
    adjusted_drift = drift + bias * volatility * 0.12
    rng = np.random.default_rng(seed)
    paths = np.empty((int(scenario_count), int(horizon_bars) + 1), dtype=float)
    paths[:, 0] = spot
    for start in range(0, int(scenario_count), 100):
        end = min(start + 100, int(scenario_count))
        sampled = rng.choice(returns, size=(end - start, int(horizon_bars)), replace=True)
        sampled = sampled - drift + adjusted_drift
        paths[start:end, 1:] = spot * np.exp(np.cumsum(sampled, axis=1))
        if progress_callback:
            progress_callback(end, int(scenario_count), paths[:end].copy())
    if not np.isfinite(paths).all() or (paths <= 0).any():
        raise ValueError("Scenario simulation generated invalid prices.")
    return paths, {
        "spot": spot, "volatility_pct_per_5m": volatility * 100,
        "research_bias": bias, "evidence": evidence,
        "sample_count": len(returns), "last_candle": str(close.index[-1]),
    }


def indicator_projected_path(spot, technical, research_bias_score, horizon_bars):
    if not technical or not technical.get("available"):
        return None, {"score": 0.0, "label": "Unavailable"}
    spot = float(spot)
    horizon = int(horizon_bars)
    if not np.isfinite(spot) or spot <= 0 or horizon <= 0:
        raise ValueError("Spot and projection horizon must be positive.")
    atr = max(float(technical.get("atr") or 0.0), spot * 0.0001)
    score = 0.0
    weights = 0.0
    points = {"Bullish": 1.0, "Bearish": -1.0}
    for key, weight in (("trend5", 0.34), ("trend15", 0.28), ("trend60", 0.20)):
        if technical.get(key) in points:
            score += points[technical[key]] * weight
            weights += weight
    macd = float(np.clip(float(technical.get("macd_hist") or 0.0) / atr, -1, 1))
    rsi = float(np.clip((float(technical.get("rsi") or 50.0) - 50.0) / 20.0, -1, 1))
    vwap = technical.get("vwap")
    vwap_score = float(np.clip((spot - float(vwap)) / (2 * atr), -1, 1)) if vwap is not None else 0.0
    score += 0.10 * macd + 0.08 * rsi + 0.06 * vwap_score
    weights += 0.24
    score += 0.10 * float(np.clip(float(research_bias_score or 0.0) / 0.35, -1, 1))
    weights += 0.10
    score = float(np.clip(score / max(weights, 1e-9), -1, 1))
    values = [spot]
    for step in range(1, horizon + 1):
        decay = math.exp(-step / max(float(horizon), 1.0))
        move = atr * 0.16 * score * decay
        reversion = 0.0 if vwap is None else float(np.clip((float(vwap) - values[-1]) * 0.025, -atr * 0.06, atr * 0.06))
        values.append(max(0.0, values[-1] + move + reversion))
    label = "Bullish tilt" if score > 0.15 else "Bearish tilt" if score < -0.15 else "Neutral / range"
    return np.asarray(values), {"score": score, "label": label, "atr": atr}
