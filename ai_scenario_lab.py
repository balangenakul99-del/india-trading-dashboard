import math
from datetime import datetime, time
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from market_analysis import analyze_market, render_market_analysis
from backend.scenario_engine import generate_paths as backend_generate_paths, indicator_projected_path as backend_indicator_projected_path
from megabull_api import get_megabull_api_key, get_instrument_master, get_ltp, get_index_token, parse_option_contracts, get_paper_trading_readiness, get_my_positions, get_my_orders, place_paper_limit_order

IST = ZoneInfo("Asia/Kolkata")
RISK_FREE_RATE = 0.065


def _research_bias(market, nifty, bank, read):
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
    if market is not None and not market.empty:
        vix = market[market["Instrument"] == "INDIA VIX"]
        if not vix.empty:
            vix_change = float(vix["Change %"].iloc[0])
            if vix_change >= 5:
                evidence.append("India VIX is rising sharply; volatility is widened")
            elif vix_change <= -5:
                evidence.append("India VIX is falling sharply")
    return float(np.clip(score, -0.35, 0.35)), evidence


def generate_paths(candles, market=None, nifty=None, bank=None, read=None,
                   scenario_count=1000, horizon_bars=12, seed=20261211,
                   progress_callback=None, spot_override=None):
    if candles is None or candles.empty or "Close" not in candles:
        raise ValueError("No historical candle data is available.")
    close = pd.to_numeric(candles["Close"], errors="coerce").dropna()
    if len(close) < 40:
        raise ValueError("At least 40 valid historical closes are required.")
    returns = np.log(close / close.shift(1)).replace([np.inf, -np.inf], np.nan).dropna().to_numpy()
    returns = returns[-min(len(returns), 500):]
    if len(returns) < 30:
        raise ValueError("Not enough valid historical returns to simulate.")
    spot = float(spot_override) if spot_override is not None else float(close.iloc[-1])
    bias, evidence = _research_bias(market, nifty, bank, read)
    empirical_drift = float(np.median(returns))
    vol = float(np.std(returns, ddof=1))
    if not np.isfinite(vol) or vol <= 0:
        raise ValueError("Historical volatility is not usable.")
    adjusted_drift = empirical_drift + bias * vol * 0.12
    rng = np.random.default_rng(seed)
    paths = np.empty((scenario_count, horizon_bars + 1), dtype=float)
    paths[:, 0] = spot
    for start in range(0, scenario_count, 100):
        end = min(start + 100, scenario_count)
        sampled = rng.choice(returns, size=(end-start, horizon_bars), replace=True)
        sampled = sampled - empirical_drift + adjusted_drift
        paths[start:end, 1:] = spot * np.exp(np.cumsum(sampled, axis=1))
        if progress_callback:
            progress_callback(end, scenario_count, paths[:end].copy())
    return paths, {"spot": spot, "volatility_pct_per_5m": vol * 100,
                   "research_bias": bias, "evidence": evidence,
                   "sample_count": len(returns), "last_candle": str(close.index[-1])}



def _indicator_projected_path(spot, technical, research_bias, horizon_bars):
    """Create a deterministic indicator-led reference path; not a price guarantee."""
    if not technical or not technical.get("available"):
        return None, {"score": 0.0, "label": "Unavailable"}

    atr = max(float(technical.get("atr") or 0.0), float(spot) * 0.0001)
    score = 0.0
    weights = 0.0

    # Multi-timeframe trend alignment carries the largest directional weight.
    trend_points = {"Bullish": 1.0, "Bearish": -1.0}
    for key, weight in (("trend5", 0.34), ("trend15", 0.28), ("trend60", 0.20)):
        trend = technical.get(key)
        if trend in trend_points:
            score += trend_points[trend] * weight
            weights += weight

    # Momentum, RSI and VWAP are scaled to ATR so the components remain comparable.
    macd_component = float(np.clip(
        float(technical.get("macd_hist") or 0.0) / atr, -1.0, 1.0))
    rsi_component = float(np.clip(
        (float(technical.get("rsi") or 50.0) - 50.0) / 20.0, -1.0, 1.0))
    vwap = technical.get("vwap")
    vwap_component = (float(np.clip((float(spot) - float(vwap)) / (2.0 * atr), -1.0, 1.0))
                      if vwap is not None else 0.0)
    score += 0.10 * macd_component + 0.08 * rsi_component + 0.06 * vwap_component
    weights += 0.24

    # Market-research adjustment is bounded and deliberately has a smaller influence.
    score += 0.10 * float(np.clip(float(research_bias or 0.0) / 0.35, -1.0, 1.0))
    weights += 0.10
    score = float(np.clip(score / max(weights, 1e-9), -1.0, 1.0))

    # Keep the projected drift modest, let it decay over the horizon, and anchor it
    # gently toward VWAP when available. The ATR-based envelope is shown separately.
    values = [float(spot)]
    for step in range(1, int(horizon_bars) + 1):
        decay = math.exp(-step / max(float(horizon_bars), 1.0))
        momentum_move = atr * 0.16 * score * decay
        mean_reversion = 0.0
        if vwap is not None:
            mean_reversion = float(np.clip((float(vwap) - values[-1]) * 0.025, -atr * 0.06, atr * 0.06))
        values.append(max(0.0, values[-1] + momentum_move + mean_reversion))

    label = "Bullish tilt" if score > 0.15 else "Bearish tilt" if score < -0.15 else "Neutral / range"
    return np.asarray(values), {"score": score, "label": label, "atr": atr}

def _normal_cdf(values):
    arr = np.asarray(values, dtype=float)
    erf = np.vectorize(math.erf, otypes=[float])
    return 0.5 * (1.0 + erf(arr / math.sqrt(2.0)))


def _bs_price(spot, strike, years, iv, option_type):
    spot = np.asarray(spot, dtype=float)
    years = max(float(years), 1e-10)
    iv = max(float(iv), 1e-4)
    root_t = math.sqrt(years)
    d1 = (np.log(np.maximum(spot, 1e-9) / strike) +
          (RISK_FREE_RATE + 0.5 * iv * iv) * years) / (iv * root_t)
    d2 = d1 - iv * root_t
    if option_type == "CE":
        price = spot * _normal_cdf(d1) - strike * math.exp(-RISK_FREE_RATE * years) * _normal_cdf(d2)
        intrinsic = np.maximum(spot - strike, 0)
    else:
        price = strike * math.exp(-RISK_FREE_RATE * years) * _normal_cdf(-d2) - spot * _normal_cdf(-d1)
        intrinsic = np.maximum(strike - spot, 0)
    return np.maximum(price, intrinsic)


def _implied_volatility(premium, spot, strike, years, option_type):
    intrinsic = max(spot - strike, 0.0) if option_type == "CE" else max(strike - spot, 0.0)
    if premium <= intrinsic + 0.001 or years <= 0:
        return None
    low, high = 0.01, 4.0
    for _ in range(70):
        mid = (low + high) / 2
        theoretical = float(_bs_price(np.array([spot]), strike, years, mid, option_type)[0])
        if theoretical > premium:
            high = mid
        else:
            low = mid
    iv = (low + high) / 2
    return iv if 0.02 <= iv <= 3.0 else None


def _fresh_quote_time(value):
    stamp = pd.to_datetime(value, errors="coerce")
    if pd.isna(stamp):
        raise ValueError("Quote has no valid API fetch timestamp.")
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(IST)
    else:
        stamp = stamp.tz_convert(IST)
    age = (pd.Timestamp.now(tz=IST) - stamp).total_seconds()
    if age < -60 or age > 180:
        raise ValueError(f"Option quote API fetch time is stale or invalid ({age:.0f}s old).")
    return stamp


def _option_contracts(master, underlying, option_type, spot, expiry_choice):
    required = {"name", "instrumenttype", "symbol", "token", "expiry", "strike", "lotsize"}
    if master is None or master.empty or not required.issubset(master.columns):
        raise ValueError("Angel One contract master is unavailable or incomplete.")
    frame = master[
        master["name"].astype(str).str.upper().eq(underlying.upper()) &
        master["instrumenttype"].astype(str).str.upper().eq("OPTIDX") &
        master["symbol"].astype(str).str.upper().str.endswith(option_type)
    ].copy()
    frame["expiry_dt"] = pd.to_datetime(frame["expiry"], format="%d%b%Y", errors="coerce")
    frame["strike_num"] = pd.to_numeric(frame["strike"], errors="coerce") / 100.0
    frame["lot_size"] = pd.to_numeric(frame["lotsize"], errors="coerce")
    frame = frame.dropna(subset=["expiry_dt", "strike_num", "lot_size"])
    today = pd.Timestamp.now(tz=IST).date()
    frame = frame[frame["expiry_dt"].dt.date >= today]
    expiries = sorted(frame["expiry_dt"].dt.date.unique())
    if not expiries:
        raise ValueError(f"No unexpired {underlying} {option_type} contracts found.")
    if expiry_choice == "Next expiry":
        if len(expiries) < 2:
            raise ValueError("The contract master has no second expiry.")
        expiry = expiries[1]
    else:
        expiry = expiries[0]
    frame = frame[frame["expiry_dt"].dt.date == expiry].copy()
    strikes = sorted(frame["strike_num"].unique())
    nearest = sorted(strikes, key=lambda x: abs(x - spot))[:7]
    return frame[frame["strike_num"].isin(nearest)].copy()


def _expiry_years(expiry):
    exp = pd.to_datetime(expiry, format="%d%b%Y", errors="coerce")
    if pd.isna(exp):
        return None
    expiry_dt = pd.Timestamp(datetime.combine(exp.date(), time(15, 30)), tz=IST)
    seconds = max((expiry_dt - pd.Timestamp.now(tz=IST)).total_seconds(), 60)
    return seconds / (365.0 * 24 * 60 * 60)


def evaluate_option_candidates(paths, spot, option_rows, horizon_bars, budget, deploy_pct=50.0):
    candidates = []
    rejection_reasons = []
    allocation = budget * deploy_pct / 100.0
    horizon_seconds = horizon_bars * 5 * 60
    for _, row in option_rows.iterrows():
        try:
            opt_type = str(row["symbol"])[-2:].upper()
            if opt_type not in ("CE", "PE"):
                continue
            ltp = float(row.get("ltp") or 0)
            if ltp <= 0:
                rejection_reasons.append(f"{row.get('symbol', 'contract')}: non-positive LTP")
                continue
            feed_time = _fresh_quote_time(row.get("quote_time"))
            strike = float(row["strike_num"])
            lot_size = int(float(row["lot_size"]))
            years = _expiry_years(row["expiry"])
            if lot_size <= 0 or not years:
                rejection_reasons.append(f"{row.get('symbol', 'contract')}: invalid lot size or expiry")
                continue
            iv = _implied_volatility(ltp, spot, strike, years, opt_type)
            if iv is None:
                rejection_reasons.append(f"{row.get('symbol', 'contract')}: LTP cannot produce an IV in the model's 2%–300% range")
                continue
            one_lot_cost = ltp * lot_size
            lots = int(allocation // one_lot_cost) if one_lot_cost else 0
            if lots < 1:
                rejection_reasons.append(f"{row.get('symbol', 'contract')}: one lot costs ₹{one_lot_cost:,.2f}, above the ₹{allocation:,.2f} deployment allocation")
                continue
            future_years = max(years - horizon_seconds / (365 * 24 * 60 * 60), 1e-8)
            premiums = _bs_price(paths[:, 1:], strike, future_years, iv, opt_type)
            terminal = premiums[:, -1]
            path_high = premiums.max(axis=1)
            close_low, close_high = np.percentile(terminal, [10, 90])
            high_low, high_high = np.percentile(path_high, [10, 90])
            win_prob = float(np.mean(terminal > ltp))
            expected_return = float(np.mean((terminal - ltp) / ltp))
            score = expected_return - 0.35 * (1.0 - win_prob)
            tick_raw = pd.to_numeric(pd.Series([row.get("tick_size", 5)]), errors="coerce").fillna(5).iloc[0]
            tick = max(float(tick_raw) / 100.0, 0.01)
            buy_limit = math.ceil((ltp - 1e-10) / tick) * tick
            candidates.append({
                "Option": str(row["symbol"]), "Type": opt_type, "Strike": strike,
                "Expiry": str(row["expiry"]), "Token": str(row["token"]),
                "Entry LTP": ltp, "Suggested limit": buy_limit,
                "Lot size": lot_size, "Affordable lots": lots,
                "Capital required": one_lot_cost * lots,
                "Profit probability": win_prob, "Expected return": expected_return,
                "Expected high low": float(high_low), "Expected high high": float(high_high),
                "Expected close low": float(close_low), "Expected close high": float(close_high),
                "Implied volatility": iv, "Quote time": str(feed_time), "Score": score,
            })
        except Exception as exc:
            rejection_reasons.append(f"{row.get('symbol', 'contract')}: {exc}")
            continue
    if not candidates:
        detail = "; ".join(rejection_reasons[:6])
        suffix = f" Rejections: {detail}" if detail else ""
        raise ValueError("No option passed quote freshness, IV and budget checks." + suffix)
    ranked = pd.DataFrame(candidates).sort_values("Score", ascending=False).reset_index(drop=True)
    best = ranked.iloc[0].to_dict()
    if best["Expected return"] <= 0 or best["Profit probability"] < 0.55:
        return ranked, None
    return ranked, best


@st.fragment(run_every="30s")
def _render_megabull_order_monitor(api_key):
    """Continuously reconcile read-only order/position state while this page is open."""
    with st.expander("Paper order & position monitor · auto-refresh", expanded=False):
        st.caption("Read-only MegaBull reconciliation every 30 seconds while this workspace is open. No order is placed, modified or cancelled by this monitor.")
        try:
            with st.spinner("Refreshing MegaBull paper account…"):
                snapshot = {
                    "orders": get_my_orders(api_key),
                    "positions": get_my_positions(api_key),
                    "checked_at": datetime.now(IST).strftime("%d-%b-%Y %H:%M:%S IST"),
                }
            st.session_state["megabull_reconciliation"] = snapshot
            st.session_state.pop("megabull_reconciliation_error", None)
        except Exception as reconcile_exc:
            st.session_state["megabull_reconciliation_error"] = str(reconcile_exc)
        if st.session_state.get("megabull_reconciliation_error"):
            st.warning("Latest reconciliation failed: " + st.session_state["megabull_reconciliation_error"])
        reconciliation = st.session_state.get("megabull_reconciliation")
        if reconciliation:
            st.caption(f"Last successful reconciliation: {reconciliation['checked_at']}")
            st.markdown("**Order-book response**")
            st.json(reconciliation["orders"])
            st.markdown("**Position response**")
            st.json(reconciliation["positions"])
            st.warning("Order acceptance is not proof of a fill. Unattended execution remains disabled until the exact filled-quantity, average-fill-price, pending, rejected and open-position fields are verified.")
        else:
            st.info("No successful reconciliation snapshot is available yet.")


def _inside_regular_market_window():
    """Conservative NSE cash/F&O session window; exchange holidays are not verified."""
    now = datetime.now(IST)
    return now.weekday() < 5 and time(9, 15) <= now.time().replace(tzinfo=None) <= time(15, 30)


@st.fragment(run_every="5s")
def _render_selected_trade_live_chart(api_key, underlying_label, index_token, option_token, option_label,
                                       technical, research_bias, horizon_bars, selected):
    """Poll MegaBull LTP snapshots and plot them; API has no exchange timestamp."""
    st.markdown("#### LIVE · Selected trade price monitor")
    st.caption("MegaBull LTP polling every 5 seconds while this app view is active. The projected paths re-anchor to each new LTP snapshot and use the latest scenario's indicator/research inputs. The API response has no exchange timestamp, so feed latency cannot be independently verified; this is not a tick-by-tick WebSocket feed.")
    try:
        index_quote = get_ltp(api_key, index_token)
        option_quote = get_ltp(api_key, option_token)
        now = datetime.now(IST)
        stamp = now.strftime("%H:%M:%S")
        key = f"selected_trade_ticks_{index_token}_{option_token}"
        ticks = st.session_state.get(key, [])
        ticks.append({
            "time": stamp,
            "index": float(index_quote["ltp"]),
            "option": float(option_quote["ltp"]),
        })
        st.session_state[key] = ticks[-180:]
        left, right = st.columns(2)
        left.metric(f"{underlying_label} index LTP", f"{index_quote['ltp']:,.2f}")
        right.metric(f"{option_label} option LTP", f"₹{option_quote['ltp']:,.2f}")
        chart_data = pd.DataFrame(st.session_state[key])
        if not chart_data.empty:
            live_spot = float(index_quote["ltp"])
            live_option = float(option_quote["ltp"])
            projected_index, projection_meta = backend_indicator_projected_path(
                live_spot, technical, research_bias, horizon_bars
            )
            future_x = list(range(len(chart_data), len(chart_data) + int(horizon_bars) + 1))
            history_x = list(range(len(chart_data)))
            index_fig = go.Figure()
            index_fig.add_trace(go.Scatter(x=history_x, y=chart_data["index"],
                mode="lines+markers", name="LIVE index LTP", line={"width": 2}))
            if projected_index is not None:
                index_fig.add_trace(go.Scatter(x=future_x, y=projected_index,
                    mode="lines", name="Dynamic projected index path",
                    line={"width": 3, "dash": "dash"}))
                band = projection_meta["atr"] * 0.55 * np.sqrt(np.arange(len(projected_index)))
                index_fig.add_trace(go.Scatter(x=future_x, y=projected_index + band,
                    mode="lines", line={"width": 0}, name="Projection range",
                    showlegend=False, hoverinfo="skip"))
                index_fig.add_trace(go.Scatter(x=future_x, y=np.maximum(0, projected_index - band),
                    mode="lines", line={"width": 0}, fill="tonexty",
                    fillcolor="rgba(59,130,246,0.10)", name="Indicative range",
                    hoverinfo="skip"))
            index_fig.update_layout(height=290, title=f"{underlying_label} · LIVE + projected path",
                xaxis_title="Live samples → future 5-minute steps", yaxis_title="Index points",
                template="plotly_dark", margin={"l": 8, "r": 8, "t": 38, "b": 8})
            option_fig = go.Figure()
            option_fig.add_trace(go.Scatter(x=history_x, y=chart_data["option"],
                mode="lines+markers", name="LIVE option LTP", line={"width": 2}))
            if projected_index is not None:
                try:
                    opt_type = str(selected.get("Type", "CE")).upper()
                    strike = float(selected["Strike"])
                    iv = float(selected["Implied volatility"])
                    years = _expiry_years(str(selected["Expiry"]))
                    if years:
                        remaining = max(years - (int(horizon_bars) * 5 * 60) / (365 * 24 * 60 * 60), 1e-8)
                        model_now = float(_bs_price(np.array([live_spot]), strike, years, iv, opt_type)[0])
                        model_future = _bs_price(projected_index, strike, remaining, iv, opt_type)
                        # Anchor the model curve to the observed option LTP so the
                        # projected premium path begins exactly at the live quote.
                        scale = live_option / max(model_now, 1e-6)
                        projected_option = np.maximum(0.01, model_future * scale)
                        option_fig.add_trace(go.Scatter(x=future_x, y=projected_option,
                            mode="lines", name="Dynamic projected option path",
                            line={"width": 3, "dash": "dash"}))
                        option_band = np.maximum(live_option * 0.08,
                            projected_option * 0.12) * np.sqrt(np.arange(len(projected_option)))
                        option_fig.add_trace(go.Scatter(x=future_x, y=projected_option + option_band,
                            mode="lines", line={"width": 0}, name="Projection range",
                            showlegend=False, hoverinfo="skip"))
                        option_fig.add_trace(go.Scatter(x=future_x, y=np.maximum(0, projected_option - option_band),
                            mode="lines", line={"width": 0}, fill="tonexty",
                            fillcolor="rgba(59,130,246,0.10)", name="Indicative range",
                            hoverinfo="skip"))
                except Exception as projection_exc:
                    st.caption(f"Option projection unavailable for this refresh: {projection_exc}")
            option_fig.update_layout(height=290, title=f"{option_label} · LIVE + projected path",
                xaxis_title="Live samples → future 5-minute steps", yaxis_title="Option premium (₹)",
                template="plotly_dark", margin={"l": 8, "r": 8, "t": 38, "b": 8})
            st.plotly_chart(index_fig, use_container_width=True, config={"displayModeBar": False}, key=f"live_idx_{index_token}_{option_token}")
            st.plotly_chart(option_fig, use_container_width=True, config={"displayModeBar": False}, key=f"live_opt_{index_token}_{option_token}")
            if projected_index is not None:
                st.caption(f"Projection refresh: {projection_meta['label']} · score {projection_meta['score']:+.2f} · re-anchored to latest index and option LTP. Technical indicators/research are from the latest scenario run; regenerate the scenario to refresh those inputs.")
        st.caption(f"Last API response received locally at {now.strftime('%d-%b-%Y %H:%M:%S')} IST • {len(st.session_state[key])} samples retained in this session.")
    except Exception as exc:
        st.warning(f"Live chart refresh failed; last successful samples are retained. {exc}")


def page_scenario_lab(load_data, market_snapshot, intraday_behavior, market_read,
                      instrument_master=None, full_quotes=None):
    st.subheader("AI Scenario Lab — MegaBull Live Option Data")
    st.caption("MegaBull option LTPs + Yahoo historical candles + Market Research → 1,000 simulated paths → budget-aware CE/PE ranking")
    st.warning("PAPER MODE ONLY. Market data uses MegaBull GET endpoints. The only order action is an explicitly clicked one-lot virtual LIMIT-order test; no real broker or live-money order endpoint is used. Simulated option ranges use Black–Scholes with constant implied volatility and are not guaranteed forecasts or fills.")

    api_key = get_megabull_api_key()
    if not api_key:
        st.error("MegaBull API key not found. In Streamlit Cloud → App settings → Secrets, add MEGABULL_API_KEY = \"your regenerated API key\". Never paste the key into this page or GitHub.")
        return

    try:
        master = get_instrument_master(api_key)
        contracts = {
            "NIFTY": parse_option_contracts(master, "NIFTY"),
            "BANKNIFTY": parse_option_contracts(master, "BANKNIFTY"),
        }
    except Exception as exc:
        st.error(f"MegaBull instrument download failed: {exc}")
        st.caption("Only GET requests are used. Check that your API key is current and that the MegaBull instrument CSV is available.")
        return

    with st.expander("MegaBull Auto Paper Trading — account readiness", expanded=True):
        st.caption("Read-only checks only: account profile, paper order book and paper positions. This check never places, modifies or cancels orders.")
        if st.button("Check MegaBull paper-trading access", key="check_megabull_paper_access"):
            with st.spinner("Checking MegaBull account permissions…"):
                st.session_state["megabull_readiness"] = get_paper_trading_readiness(api_key)
        readiness = st.session_state.get("megabull_readiness")
        if readiness:
            for label, title in [("account", "Account profile"), ("orders", "Paper order book"), ("positions", "Paper positions")]:
                check = readiness.get(label, {})
                if check.get("ok"):
                    payload = check.get("payload")
                    if isinstance(payload, dict):
                        nested = payload.get("data", payload)
                        if isinstance(nested, dict):
                            safe = {}
                            for key, value in nested.items():
                                k = str(key).lower()
                                if any(term in k for term in ("premium", "expiry", "virtual", "balance", "plan", "status", "subscription")):
                                    if isinstance(value, (str, int, float, bool)) or value is None:
                                        safe[str(key)] = value
                            st.success(f"{title}: accessible")
                            if safe:
                                st.json(safe)
                        else:
                            st.success(f"{title}: accessible")
                    elif isinstance(payload, list):
                        st.success(f"{title}: accessible — {len(payload)} records returned")
                    else:
                        st.success(f"{title}: accessible")
                else:
                    st.error(f"{title}: unavailable — {check.get('error', 'Unknown API error')}")
            all_ok = all(readiness.get(k, {}).get("ok") for k in ("account", "orders", "positions"))
            if all_ok:
                st.info("The three read-only API routes are accessible. This does not yet verify option-order acceptance, fill behaviour, or plan limits.")
            else:
                st.warning("Automatic paper execution remains disabled until the relevant MegaBull API permissions are confirmed.")
        else:
            st.info("Run the read-only check first. The result will tell us whether your current MegaBull account can access its order and position APIs.")

    _render_megabull_order_monitor(api_key)

    c1, c2, c3 = st.columns(3)
    with c1:
        underlying = st.selectbox("Underlying", ["NIFTY", "BANKNIFTY"], key="scenario_underlying")
    with c2:
        budget = st.number_input("Maximum option-buying budget (₹)", 100.0, 10000000.0, 1500.0, 100.0, key="scenario_budget")
    with c3:
        deploy_pct = st.slider("Maximum budget to deploy (%)", 10, 100, 90, 5, key="scenario_deploy_pct")

    available = contracts[underlying]
    expiry_dates = sorted(available["expiry_date"].drop_duplicates().tolist())
    if not expiry_dates:
        st.error(f"No unexpired {underlying} options were found in MegaBull's instrument CSV.")
        return

    c4, c5, c6 = st.columns(3)
    with c4:
        horizon = st.selectbox("Forecast horizon", [6, 12, 18, 24], index=1,
                               format_func=lambda x: f"{x*5} minutes", key="scenario_horizon")
    with c5:
        expiry_date = st.selectbox("Option expiry", expiry_dates,
            index=0, format_func=lambda d: d.strftime("%d %b %Y"), key="scenario_expiry")
    with c6:
        strike_scan = st.selectbox("Strike search width", [21, 41, 61], index=2,
            format_func=lambda n: f"{n} strikes (wide search)", key="scenario_strike_scan")
    lot_defaults = {"NIFTY": 65, "BANKNIFTY": 30}
    fallback_lot_size = st.number_input("Lot size if not in CSV", min_value=1, max_value=10000,
        value=lot_defaults[underlying], step=1, key=f"scenario_lot_size_{underlying}")
    tick_fallback = st.number_input("Tick size fallback (₹)", min_value=0.01, max_value=10.0,
        value=0.05, step=0.01, format="%.2f", key="scenario_tick_size")
    st.caption("Contract tokens, strikes, expiry and option premiums are fetched from MegaBull. If its CSV does not contain lot size or tick size, the editable fallback values above are used; verify them with your broker.")

    if st.button("Fetch live CE/PE prices & generate 1,000 outcomes", type="primary", key="run_scenario_lab"):
        st.session_state.pop("scenario_result", None)
        symbol = "^NSEI" if underlying == "NIFTY" else "^NSEBANK"
        candles = load_data(symbol, "5d", "5m")
        if candles.empty:
            st.error("Yahoo Finance did not return enough 5-minute historical candles for the simulation.")
        else:
            try:
                candles_15m = load_data(symbol, "10d", "15m")
                candles_60m = load_data(symbol, "1mo", "60m")
                technical_analysis = analyze_market(candles, candles_15m, candles_60m)
                with st.spinner("Fetching current underlying price from MegaBull…"):
                    index_token = get_index_token(master, underlying)
                    spot_quote = get_ltp(api_key, index_token)
                spot = float(spot_quote["ltp"])

                market = market_snapshot()
                nifty = intraday_behavior("^NSEI")
                bank = intraday_behavior("^NSEBANK")
                read = market_read(market, nifty, bank)

                progress = st.progress(0, text="Initialising 1,000-path simulation…")
                status = st.empty()
                animation_area = st.empty()

                def on_progress(done, total, paths_generated):
                    progress.progress(int(done * 100 / total),
                        text=f"Generating market paths: {done:,} / {total:,}")
                    status.caption(f"Computed {done:,} of {total:,} paths.")
                    # Animate the paths as they are generated, rather than waiting
                    # for option ranking to finish successfully.
                    if done == total or done % 200 == 0:
                        partial = paths_generated
                        fig_live = go.Figure()
                        x_live = list(range(partial.shape[1]))
                        for path in partial[:180]:
                            fig_live.add_trace(go.Scatter(
                                x=x_live, y=path, mode="lines",
                                line={"width": 1, "color": "rgba(80,150,220,0.18)"},
                                showlegend=False, hoverinfo="skip"))
                        median_live = np.median(partial, axis=0)
                        fig_live.add_trace(go.Scatter(
                            x=x_live, y=median_live, mode="lines",
                            line={"width": 3}, name="Live median path"))
                        fig_live.update_layout(
                            height=360, margin={"l": 8, "r": 8, "t": 20, "b": 8},
                            title=f"Building {done:,} of {total:,} scenarios",
                            xaxis_title="Future 5-minute candle",
                            yaxis_title="Underlying index level",
                            template="plotly_dark", showlegend=True)
                        animation_area.plotly_chart(
                            fig_live, use_container_width=True,
                            config={"displayModeBar": False}, key=f"scenario_build_{done}")

                paths, meta = backend_generate_paths(
                    candles, market, nifty, bank, read, 1000, int(horizon),
                    progress_callback=on_progress, spot_override=spot
                )

                expiry_contracts = available[available["expiry_date"] == expiry_date].copy()
                nearest_strikes = sorted(
                    expiry_contracts["strike_num"].dropna().unique(),
                    key=lambda strike: abs(float(strike) - spot)
                )[:int(strike_scan)]
                shortlist = expiry_contracts[expiry_contracts["strike_num"].isin(nearest_strikes)].copy()
                shortlist = shortlist.sort_values(["strike_num", "option_type"])

                if shortlist.empty:
                    raise RuntimeError("No near-the-money CE/PE contracts were found for the selected expiry.")

                quote_rows = []
                quote_errors = []
                st.caption(f"Wide strike scan: {len(nearest_strikes)} strikes × CE/PE (up to {len(shortlist)} contracts). This deliberately checks farther OTM contracts for lower premiums; affordability and risk are still validated.")
                quote_progress = st.progress(0, text="Fetching MegaBull option LTPs…")
                total_quotes = len(shortlist)
                for number, (_, contract) in enumerate(shortlist.iterrows(), start=1):
                    try:
                        quote = get_ltp(api_key, contract["token"])
                        if quote.get("exchange") and quote["exchange"].upper() != "NFO":
                            raise RuntimeError("MegaBull did not identify this as an NFO contract.")
                        csv_lot = contract.get("lot_size")
                        lot_size = int(csv_lot) if pd.notna(csv_lot) and float(csv_lot) > 0 else int(fallback_lot_size)
                        csv_tick = contract.get("tick_size")
                        tick_size = float(csv_tick) if pd.notna(csv_tick) and float(csv_tick) > 0 else float(tick_fallback)
                        quote_rows.append({
                            "symbol": contract["symbol"],
                            "token": contract["token"],
                            "strike_num": float(contract["strike_num"]),
                            "lot_size": lot_size,
                            "expiry": contract["expiry"],
                            "ltp": float(quote["ltp"]),
                            "quote_time": quote["fetched_at"],
                            "tick_size": tick_size * 100.0,
                        })
                    except Exception as quote_exc:
                        quote_errors.append(f"{contract['symbol']}: {quote_exc}")
                    quote_progress.progress(int(number * 100 / total_quotes),
                        text=f"Fetching option quotes: {number:,} / {total_quotes:,}")

                if not quote_rows:
                    details = "; ".join(quote_errors[:3])
                    raise RuntimeError("MegaBull did not return any usable near-ATM option prices. " + details)

                allocation = float(budget) * float(deploy_pct) / 100.0
                budget_scan = pd.DataFrame(quote_rows)
                if not budget_scan.empty:
                    budget_scan["One-lot cost"] = budget_scan["ltp"] * budget_scan["lot_size"]
                    budget_scan["Within allocation"] = budget_scan["One-lot cost"] <= allocation
                    budget_scan["Option"] = budget_scan["symbol"]
                    budget_scan["LTP"] = budget_scan["ltp"]
                    budget_scan = budget_scan.sort_values("One-lot cost").reset_index(drop=True)

                ranking_error = None
                try:
                    ranked, selected = evaluate_option_candidates(
                        paths, spot, pd.DataFrame(quote_rows), int(horizon),
                        float(budget), float(deploy_pct)
                    )
                    # Do not let option-premium simulation override a conflicting
                    # multi-timeframe underlying trend assessment.
                    if selected is not None:
                        expected_type = "CE" if technical_analysis.get("bias") == "CE bias" else "PE" if technical_analysis.get("bias") == "PE bias" else None
                        if expected_type is None:
                            selected = None
                            ranking_error = "Technical analysis is mixed or incomplete; directional option selection is blocked."
                        elif selected.get("Type") != expected_type:
                            selected = None
                            ranking_error = f"Top-ranked contract conflicts with the technical {expected_type} bias; no trade is selected."
                except ValueError as rank_exc:
                    # Preserve the generated paths and graph even if no contract
                    # passes the IV, freshness or budget filters.
                    ranked, selected = pd.DataFrame(), None
                    ranking_error = str(rank_exc)

                st.session_state["scenario_result"] = {
                    "paths": paths, "meta": meta, "options": ranked,
                    "selected_option": selected, "underlying": underlying,
                    "horizon": int(horizon), "budget": float(budget),
                    "spot": spot, "spot_quote": spot_quote,
                    "expiry": expiry_date.strftime("%d %b %Y"),
                    "quote_errors": quote_errors,
                    "quote_count": len(quote_rows),
                    "budget_scan": budget_scan,
                    "allocation": allocation,
                    "strike_scan": int(strike_scan),
                    "ranking_error": ranking_error,
                    "technical_analysis": technical_analysis,
                }
                progress.progress(100, text="1,000 / 1,000 paths generated • option checks complete")
                if ranking_error:
                    status.warning(f"Generated 1,000 scenarios and fetched {len(quote_rows)} option quotes, but no option passed the filters.")
                else:
                    status.success(f"Fetched {len(quote_rows)} option quotes from MegaBull and completed the ranking.")
            except Exception as exc:
                st.error(f"Scenario engine stopped safely: {exc}")

    result = st.session_state.get("scenario_result")
    if not result:
        st.info("Choose the underlying, expiry and budget, then fetch MegaBull option prices to generate the 1,000 scenarios.")
        return

    paths, meta = result["paths"], result["meta"]
    st.markdown("#### 1 · Live market inputs")
    a, b, c = st.columns(3)
    a.metric(f"{result['underlying']} index LTP", f"₹{result['spot']:,.2f}")
    b.metric("MegaBull option quotes fetched", f"{result.get('quote_count', len(result['options'])):,}")
    c.metric("Selected expiry", result["expiry"])
    st.caption(f"Underlying LTP fetched from MegaBull at {result['spot_quote']['fetched_at']} IST. MegaBull's documented LTP response does not include an exchange-feed timestamp; this is the local API fetch time, not an independently verified exchange timestamp.")
    if result["quote_errors"]:
        with st.expander("Contracts skipped because their quotes were unavailable"):
            st.write("\n".join(result["quote_errors"]))

    st.markdown("#### 2 · Creation of 1,000 market outcomes")
    st.metric("Scenarios generated", f"{len(paths):,} / 1,000")
    fig = go.Figure()
    x = list(range(paths.shape[1]))
    for i in range(min(180, len(paths))):
        fig.add_trace(go.Scatter(x=x, y=paths[i], mode="lines",
            line={"width": 1, "color": "rgba(80,150,220,0.13)"}, showlegend=False, hoverinfo="skip"))
    median = np.median(paths, axis=0)
    p10, p90 = np.percentile(paths, [10, 90], axis=0)
    fig.add_trace(go.Scatter(x=x, y=p90, mode="lines", line={"width": 1, "dash": "dot"}, name="90th percentile"))
    fig.add_trace(go.Scatter(x=x, y=p10, mode="lines", line={"width": 1, "dash": "dot"},
        name="10th percentile", fill="tonexty", fillcolor="rgba(59,130,246,0.08)"))
    fig.add_trace(go.Scatter(x=x, y=median, mode="lines", line={"width": 3}, name="1,000-scenario median"))
    projected, projection_meta = backend_indicator_projected_path(
        result["spot"], result.get("technical_analysis"),
        meta.get("research_bias", 0.0), result["horizon"]
    )
    if projected is not None:
        fig.add_trace(go.Scatter(
            x=x, y=projected, mode="lines",
            line={"width": 3, "dash": "dash"}, name="Indicator-led projected path"
        ))
    fig.add_hline(y=result["spot"], line_dash="dash", annotation_text="Starting index level")
    fig.update_layout(height=420, margin={"l": 8, "r": 8, "t": 25, "b": 8},
        xaxis_title="Future 5-minute candle", yaxis_title="Underlying index level",
        template="plotly_dark", hovermode="x")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.caption(f"Historical Yahoo sample {meta['sample_count']} returns • 5m volatility {meta['volatility_pct_per_5m']:.3f}% • Latest historical candle {meta['last_candle']}")
    if projected is not None:
        st.info(
            f"Indicator-led path: {projection_meta['label']} • directional score "
            f"{projection_meta['score']:+.2f}. It combines 5m/15m/60m trend alignment, "
            "MACD, RSI, VWAP and the bounded Market Research bias. The dashed line is "
            "a deterministic reference scenario; the percentile envelope and 1,000 "
            "simulated paths show uncertainty."
        )
    else:
        st.warning("Indicator-led projection is unavailable because the technical inputs are incomplete.")
    render_market_analysis(result.get("technical_analysis"))
    st.markdown("#### 3 · Market Research context")
    st.write("; ".join(meta["evidence"]) if meta["evidence"] else "No directional research adjustment was available.")
    st.caption(f"Bounded research bias: {meta['research_bias']:+.3f}. Headlines are not treated as causal price signals.")
    st.markdown("#### 4 · Option contract ranking")
    options = result["options"]
    if options.empty:
        st.info("No option candidate passed the validation filters in this run. The generated scenario graph is still available above.")
    else:
        table = options[["Option", "Token", "Entry LTP", "Suggested limit", "Expiry", "Lot size",
            "Affordable lots", "Capital required", "Profit probability", "Expected return", "Score"]].copy()
        table["Profit probability"] = (table["Profit probability"] * 100).round(1).astype(str) + "%"
        table["Expected return"] = (table["Expected return"] * 100).round(1).astype(str) + "%"
        st.dataframe(table, use_container_width=True, hide_index=True)
    selected = result["selected_option"]
    if selected is None:
        reason = result.get("ranking_error")
        if reason:
            st.warning(f"NO TRADE — {reason}")
        else:
            st.warning("NO TRADE. No option passed the positive expected-return and 55% simulated profitable-close checks within your budget.")
        scan = result.get("budget_scan", pd.DataFrame())
        if not scan.empty:
            st.markdown("#### Cheapest contracts found in the wide scan")
            st.caption(f"Your premium allocation is ₹{result.get('allocation', 0):,.2f}. These are market quotes, not recommendations. Complete lots only.")
            display_scan = scan[["Option", "token", "strike_num", "ltp", "lot_size", "One-lot cost", "Within allocation"]].head(12).copy()
            display_scan.columns = ["Contract", "Token", "Strike", "LTP (₹)", "Units per lot", "One-lot premium (₹)", "Fits budget"]
            st.dataframe(display_scan, use_container_width=True, hide_index=True)
    else:
        st.success(f"Selected paper candidate: {selected['Option']} • {selected['Profit probability']*100:.1f}% simulated profitable-close probability")
        st.title(selected["Option"])
        a, b, c, d = st.columns(4)
        a.metric("Current option LTP", f"₹{selected['Entry LTP']:.2f}")
        b.metric("Suggested buy limit", f"₹{selected['Suggested limit']:.2f}")
        c.metric("Expected high range", f"₹{selected['Expected high low']:.2f} – ₹{selected['Expected high high']:.2f}")
        d.metric("Expected close range", f"₹{selected['Expected close low']:.2f} – ₹{selected['Expected close high']:.2f}")
        e, f, g, h = st.columns(4)
        e.metric("Lot size", f"{selected['Lot size']:,}")
        f.metric("Suggested lots", f"{selected['Affordable lots']:,}")
        g.metric("Premium outlay", f"₹{selected['Capital required']:,.2f}")
        h.metric("Budget remaining", f"₹{result['budget']-selected['Capital required']:,.2f}")
        st.caption(f"Expiry {selected['Expiry']} • Implied volatility {selected['Implied volatility']*100:.1f}% • API fetch time {selected['Quote time']} IST • Horizon {result['horizon']*5} minutes")
        st.warning("Expected high is the 10th–90th percentile of each path's maximum option premium. Expected close is the 10th–90th percentile at the horizon. IV is held constant; actual IV, bid/ask spread, liquidity, slippage and charges can materially change outcomes. Suggested limit is an LTP-based paper reference, not an ask price or guaranteed fill.")

        _render_selected_trade_live_chart(
            api_key, result["underlying"], result["spot_quote"]["instrumentToken"],
            selected["Token"], selected["Option"],
            result.get("technical_analysis"), meta.get("research_bias", 0.0),
            result["horizon"], selected
        )

        st.markdown("#### Market session and paper-order safety")
        market_window = _inside_regular_market_window()
        now_ist = datetime.now(IST)
        if market_window:
            st.success(f"Within regular NSE session window · {now_ist.strftime('%d-%b-%Y %H:%M:%S')} IST")
            st.caption("Weekday/time window only; exchange holidays and special sessions are not independently checked.")
        else:
            st.warning(f"Outside regular NSE session window · {now_ist.strftime('%d-%b-%Y %H:%M:%S')} IST. Paper order submission is blocked here.")
        st.markdown("#### MegaBull order-acceptance test")
        st.caption("This is a one-time manual test of the virtual order endpoint. It sends one LIMIT BUY for one complete lot using MegaBull virtual funds. It does not place a real broker order.")
        readiness_now = st.session_state.get("megabull_readiness", {})
        ready_now = all(readiness_now.get(k, {}).get("ok") for k in ("account", "orders", "positions"))
        test_order_key = f"megabull_order_test_{selected['Token']}"
        if not ready_now:
            st.warning("Run the three read-only readiness checks successfully before testing order acceptance.")
        elif st.button("Submit one-lot BUY limit paper test", key="submit_megabull_paper_test", disabled=(not market_window) or bool(st.session_state.get(test_order_key)) or bool(st.session_state.get("megabull_order_submission_uncertain"))):
            try:
                with st.spinner("Submitting one virtual-money LIMIT order…"):
                    live_positions = get_my_positions(api_key)
                    # A non-empty positions response blocks this test; never add to an
                    # existing position while validating the endpoint.
                    pos_data = live_positions.get("data", live_positions) if isinstance(live_positions, dict) else live_positions
                    if isinstance(pos_data, dict):
                        pos_data = pos_data.get("content", pos_data.get("positions", []))
                    if isinstance(pos_data, list) and len(pos_data) > 0:
                        raise RuntimeError("A paper position already exists. This acceptance test is blocked to avoid adding exposure.")
                    order_result = place_paper_limit_order(
                        api_key, selected["Token"], int(selected["Lot size"]),
                        float(selected["Suggested limit"])
                    )
                st.session_state[test_order_key] = order_result
                st.success("MegaBull accepted the HTTP request. Check the returned order status below; acceptance is not proof of a fill.")
            except Exception as order_exc:
                if "timed out" in str(order_exc).lower() or "before trying again" in str(order_exc).lower():
                    st.session_state["megabull_order_submission_uncertain"] = True
                st.error(str(order_exc))
        if st.session_state.get(test_order_key):
            st.json(st.session_state[test_order_key]["response"])
            st.caption("If the response is unclear or the request timed out, inspect MegaBull's order book before attempting another submission. No automatic retry is performed.")
    st.download_button("Download option candidate ranking", options.to_csv(index=False),
        "india_trading_option_candidates.csv", "text/csv")
    st.caption("Yahoo provides historical 5-minute candles; MegaBull supplies current index and option LTP snapshots. The guarded one-lot test is the only order submission in this page; it is a virtual-money LIMIT BUY and is never retried automatically. No order modification or cancellation is automated.")
