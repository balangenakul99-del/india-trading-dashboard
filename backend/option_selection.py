"""UI-independent option candidate ranking for research, not order authorization."""
from __future__ import annotations

import math
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
RISK_FREE_RATE = 0.065


def normal_cdf(values):
    array = np.asarray(values, dtype=float)
    erf = np.vectorize(math.erf, otypes=[float])
    return 0.5 * (1.0 + erf(array / math.sqrt(2.0)))


def black_scholes_price(spot, strike, years, iv, option_type, rate=RISK_FREE_RATE):
    spot = np.asarray(spot, dtype=float)
    strike, years, iv = float(strike), max(float(years), 1e-10), max(float(iv), 1e-4)
    if not np.isfinite(strike) or strike <= 0:
        raise ValueError("Strike must be positive and finite.")
    if option_type not in ("CE", "PE"):
        raise ValueError("Option type must be CE or PE.")
    rate = float(rate)
    if not np.isfinite(rate):
        raise ValueError("Risk-free rate must be finite.")
    root_t = math.sqrt(years)
    d1 = (np.log(np.maximum(spot, 1e-9) / strike) +
          (rate + 0.5 * iv * iv) * years) / (iv * root_t)
    d2 = d1 - iv * root_t
    if option_type == "CE":
        price = spot * normal_cdf(d1) - strike * math.exp(-rate * years) * normal_cdf(d2)
        intrinsic = np.maximum(spot - strike, 0)
    else:
        price = strike * math.exp(-rate * years) * normal_cdf(-d2) - spot * normal_cdf(-d1)
        intrinsic = np.maximum(strike - spot, 0)
    return np.maximum(price, intrinsic)

def black_scholes_greeks(spot, strike, years, iv, option_type, rate=RISK_FREE_RATE):
    """Return European option premium and Greeks for a scalar spot price."""
    spot, strike, years, iv, rate = map(float, (spot, strike, years, iv, rate))
    if not all(np.isfinite(value) for value in (spot, strike, years, iv, rate)):
        return None
    if spot <= 0 or strike <= 0 or years <= 0 or iv <= 0:
        return None
    if option_type not in ("CE", "PE"):
        return None

    root_t = math.sqrt(years)
    sigma_root_t = iv * root_t
    discount = math.exp(-rate * years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * years) / sigma_root_t
    d2 = d1 - sigma_root_t
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    cdf_d1 = float(normal_cdf(d1))
    cdf_d2 = float(normal_cdf(d2))

    if option_type == "CE":
        delta = cdf_d1
        theta_annual = -(spot * pdf * iv) / (2.0 * root_t) - rate * strike * discount * cdf_d2
    else:
        delta = cdf_d1 - 1.0
        theta_annual = -(spot * pdf * iv) / (2.0 * root_t) + rate * strike * discount * float(normal_cdf(-d2))

    premium = float(black_scholes_price(np.array([spot]), strike, years, iv, option_type, rate=rate)[0])
    gamma = pdf / (spot * sigma_root_t)
    vega = spot * pdf * root_t / 100.0
    return {
        "Theoretical premium": premium,
        "Delta": delta,
        "Gamma": gamma,
        "Theta/day": theta_annual / 365.0,
        "Vega per 1 IV point": vega,
    }


def implied_volatility(premium, spot, strike, years, option_type):
    premium, spot, strike, years = map(float, (premium, spot, strike, years))
    if not all(np.isfinite(v) for v in (premium, spot, strike, years)) or premium <= 0 or spot <= 0 or strike <= 0 or years <= 0:
        return None
    intrinsic = max(spot - strike, 0.0) if option_type == "CE" else max(strike - spot, 0.0) if option_type == "PE" else None
    if intrinsic is None or premium <= intrinsic + 0.001:
        return None
    low, high = 0.01, 4.0
    # The market premium must be bracketed by model prices. Without this
    # check, bisection can return the upper volatility bound for an
    # unrepresentable premium and falsely label it as a valid implied vol.
    low_price = float(black_scholes_price(np.array([spot]), strike, years, low, option_type)[0])
    high_price = float(black_scholes_price(np.array([spot]), strike, years, high, option_type)[0])
    if premium < low_price - 0.01 or premium > high_price + 0.01:
        return None
    for _ in range(70):
        mid = (low + high) / 2
        theoretical = float(black_scholes_price(np.array([spot]), strike, years, mid, option_type)[0])
        if theoretical > premium:
            high = mid
        else:
            low = mid
    iv = (low + high) / 2
    return iv if 0.02 <= iv <= 3.0 else None


def expiry_years(expiry, now=None):
    exp = pd.to_datetime(expiry, format="%d%b%Y", errors="coerce")
    if pd.isna(exp):
        return None
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    expiry_dt = pd.Timestamp(datetime.combine(exp.date(), time(15, 30)), tz=IST)
    seconds = (expiry_dt - pd.Timestamp(current).tz_convert(IST)).total_seconds()
    if seconds <= 0:
        return None
    return seconds / (365.0 * 24 * 60 * 60)


def _quote_age(quote_time, now=None):
    stamp = pd.to_datetime(quote_time, errors="coerce")
    if pd.isna(stamp):
        raise ValueError("Quote has no valid local API fetch timestamp.")
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(IST)
    else:
        stamp = stamp.tz_convert(IST)
    current = pd.Timestamp(now or datetime.now(IST))
    if current.tzinfo is None:
        current = current.tz_localize(IST)
    else:
        current = current.tz_convert(IST)
    age = (current - stamp).total_seconds()
    if age < -2 or age > 30:
        raise ValueError(f"Local quote fetch time is stale or invalid ({age:.0f}s old).")
    return stamp


def rank_option_candidates(paths, spot, option_rows, horizon_bars,
                           budget=2000.0, deploy_pct=90.0, now=None):
    """Rank option contracts from simulated paths; does not authorize execution.

    Requires lot size and tick size from the instrument master. No guessed
    lot-size or tick-size fallbacks are accepted. Local fetch time is only a
    local-age check, never proof of exchange timestamp freshness.
    """
    if not isinstance(paths, np.ndarray) or paths.ndim != 2 or paths.shape[0] < 2 or paths.shape[1] < 2:
        raise ValueError("Scenario paths must be a valid two-dimensional simulation array.")
    if not np.isfinite(paths).all() or (paths <= 0).any():
        raise ValueError("Scenario paths contain invalid prices.")
    spot, budget, deploy_pct = float(spot), float(budget), float(deploy_pct)
    horizon_bars = int(horizon_bars)
    if not np.isfinite(spot) or spot <= 0 or budget <= 0 or budget > 1500 or not 0 < deploy_pct <= 90 or horizon_bars <= 0:
        raise ValueError("Budget, deployment, spot or horizon violates the F&O research limits.")
    if len(paths[0]) != horizon_bars + 1:
        raise ValueError("Scenario path length does not match the forecast horizon.")
    if option_rows is None or option_rows.empty:
        raise ValueError("No option contracts were supplied.")
    allocation = budget * deploy_pct / 100.0
    horizon_seconds = horizon_bars * 5 * 60
    candidates, rejections = [], []
    for _, row in option_rows.iterrows():
        symbol = str(row.get("symbol", "contract"))
        try:
            option_type = str(row.get("symbol", ""))[-2:].upper()
            if option_type not in ("CE", "PE"):
                raise ValueError("Unknown option type.")
            premium = float(row.get("ltp"))
            strike = float(row.get("strike_num"))
            lot_raw = pd.to_numeric(pd.Series([row.get("lot_size")]), errors="coerce").iloc[0]
            tick_raw = pd.to_numeric(pd.Series([row.get("tick_size")]), errors="coerce").iloc[0]
            if not np.isfinite(premium) or premium <= 0:
                raise ValueError("Non-positive option LTP.")
            if not np.isfinite(strike) or strike <= 0:
                raise ValueError("Invalid strike.")
            if not pd.notna(lot_raw) or float(lot_raw) <= 0 or not float(lot_raw).is_integer():
                raise ValueError("Verified lot size missing from instrument master; no fallback is permitted.")
            if not pd.notna(tick_raw) or float(tick_raw) <= 0:
                raise ValueError("Verified tick size missing from instrument master; no fallback is permitted.")
            lot_size = int(lot_raw)
            tick = float(tick_raw) / 100.0  # Existing MegaBull CSV conversion: tick size is in paise.
            if tick <= 0 or tick > 1:
                raise ValueError("Instrument tick size is outside the supported range.")
            quote_time = _quote_age(row.get("quote_time"), now=now)
            years = expiry_years(row.get("expiry"), now=now)
            if years is None:
                raise ValueError("Contract expiry has passed or is invalid.")
            one_lot_cost = premium * lot_size
            if one_lot_cost > allocation:
                raise ValueError(f"One lot costs ₹{one_lot_cost:,.2f}, above the ₹{allocation:,.2f} deployment allocation.")
            iv = implied_volatility(premium, spot, strike, years, option_type)
            if iv is None:
                raise ValueError("LTP cannot produce a usable implied volatility in the model's 2%–300% range.")
            future_years = max(years - horizon_seconds / (365 * 24 * 60 * 60), 1e-8)
            premiums = black_scholes_price(paths[:, 1:], strike, future_years, iv, option_type)
            terminal, path_high = premiums[:, -1], premiums.max(axis=1)
            close_low, close_high = np.percentile(terminal, [10, 90])
            high_low, high_high = np.percentile(path_high, [10, 90])
            probability = float(np.mean(terminal > premium))
            expected_return = float(np.mean((terminal - premium) / premium))
            score = expected_return - 0.35 * (1.0 - probability)
            # A BUY limit must not be rounded above the observed LTP.
            buy_limit = math.floor((premium + 1e-10) / tick) * tick
            if buy_limit <= 0:
                raise ValueError("LTP is below one valid tick.")
            candidates.append({
                "Option": symbol, "Type": option_type, "Strike": strike,
                "Expiry": str(row["expiry"]), "Token": str(row["token"]),
                "Entry LTP": premium, "Suggested limit": buy_limit,
                "Lot size": lot_size, "Affordable lots": 1,
                "Capital required": one_lot_cost,
                "Profit probability": probability, "Expected return": expected_return,
                "Expected high low": float(high_low), "Expected high high": float(high_high),
                "Expected close low": float(close_low), "Expected close high": float(close_high),
                "Implied volatility": iv, "Quote time": str(quote_time),
                "Exchange timestamp": row.get("exchange_timestamp"),
                "Exchange timestamp verified": (
                    row.get("exchange_timestamp_verified") is True
                    or (type(row.get("exchange_timestamp_verified")).__name__ == "bool_" and bool(row.get("exchange_timestamp_verified")))
                ),
                "Score": score,
            })
        except Exception as exc:
            rejections.append(f"{symbol}: {exc}")
    if not candidates:
        details = "; ".join(rejections[:6])
        raise ValueError("No option passed verified-contract, local quote-age, IV and budget checks." + (f" Rejections: {details}" if details else ""))
    ranked = pd.DataFrame(candidates).sort_values("Score", ascending=False).reset_index(drop=True)
    best = ranked.iloc[0].to_dict()
    if best["Expected return"] <= 0 or best["Profit probability"] < 0.55:
        return ranked, None
    return ranked, best
