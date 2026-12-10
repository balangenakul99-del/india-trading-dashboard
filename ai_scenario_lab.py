import math
from datetime import datetime, time
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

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
                   progress_callback=None):
    if candles is None or candles.empty or "Close" not in candles:
        raise ValueError("No historical candle data is available.")
    close = pd.to_numeric(candles["Close"], errors="coerce").dropna()
    if len(close) < 40:
        raise ValueError("At least 40 valid historical closes are required.")
    returns = np.log(close / close.shift(1)).replace([np.inf, -np.inf], np.nan).dropna().to_numpy()
    returns = returns[-min(len(returns), 500):]
    if len(returns) < 30:
        raise ValueError("Not enough valid historical returns to simulate.")
    spot = float(close.iloc[-1])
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
            progress_callback(end, scenario_count)
    return paths, {"spot": spot, "volatility_pct_per_5m": vol * 100,
                   "research_bias": bias, "evidence": evidence,
                   "sample_count": len(returns), "last_candle": str(close.index[-1])}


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
        raise ValueError("Quote has no valid exchange-feed timestamp.")
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(IST)
    else:
        stamp = stamp.tz_convert(IST)
    age = (pd.Timestamp.now(tz=IST) - stamp).total_seconds()
    if age < -60 or age > 180:
        raise ValueError(f"Option quote is stale or invalid ({age:.0f}s old).")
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
    allocation = budget * deploy_pct / 100.0
    horizon_seconds = horizon_bars * 5 * 60
    for _, row in option_rows.iterrows():
        try:
            opt_type = str(row["symbol"])[-2:].upper()
            if opt_type not in ("CE", "PE"):
                continue
            ltp = float(row.get("ltp") or 0)
            if ltp <= 0:
                continue
            feed_time = _fresh_quote_time(row.get("exchFeedTime"))
            strike = float(row["strike_num"])
            lot_size = int(float(row["lot_size"]))
            years = _expiry_years(row["expiry"])
            if lot_size <= 0 or not years:
                continue
            iv = _implied_volatility(ltp, spot, strike, years, opt_type)
            if iv is None:
                continue
            one_lot_cost = ltp * lot_size
            lots = int(allocation // one_lot_cost) if one_lot_cost else 0
            if lots < 1:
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
        except Exception:
            continue
    if not candidates:
        raise ValueError("No option contract passed quote freshness, IV and budget checks. Confirm Angel One quotes, market hours and budget.")
    ranked = pd.DataFrame(candidates).sort_values("Score", ascending=False).reset_index(drop=True)
    best = ranked.iloc[0].to_dict()
    if best["Expected return"] <= 0 or best["Profit probability"] < 0.55:
        return ranked, None
    return ranked, best


def page_scenario_lab(load_data, market_snapshot, intraday_behavior, market_read,
                      instrument_master=None, full_quotes=None):
    st.subheader("AI Scenario Lab — Option Buyer")
    st.caption("1,000 simulated index paths → real CE/PE contracts → budget filter → option premium ranges")
    st.warning("Paper research only. Premium projections use Black–Scholes pricing calibrated to a fresh Angel One LTP and inferred IV, assuming constant IV. This is an approximation, not a guaranteed forecast or fill. No orders are sent.")
    c1, c2, c3 = st.columns(3)
    with c1:
        underlying = st.selectbox("Underlying", ["NIFTY", "BANKNIFTY"], key="scenario_underlying")
    with c2:
        budget = st.number_input("Your maximum option-buying budget (₹)", min_value=100.0,
                                 max_value=10000000.0, value=10000.0, step=500.0, key="scenario_budget")
    with c3:
        deploy_pct = st.slider("Maximum budget to deploy (%)", 10, 100, 50, 5, key="scenario_deploy_pct")
    c4, c5 = st.columns(2)
    with c4:
        horizon = st.selectbox("Forecast horizon", [6, 12, 18, 24], index=1,
                               format_func=lambda x: f"{x*5} minutes", key="scenario_horizon")
    with c5:
        expiry_choice = st.selectbox("Option expiry", ["Nearest expiry", "Next expiry"], key="scenario_expiry_choice")
    st.caption("Budget limits premium outlay. Brokerage, taxes, slippage and an extra reserve are not included; keep spare cash for charges.")
    ready = bool(st.session_state.get("angel_jwt") and st.session_state.get("angel_api") and st.session_state.get("angel_client"))
    if not ready:
        st.error("Connect an Angel One read-only market-data session in F&O Desk → Angel One Live Data. Without actual option quotes, the lab will not invent a contract or buy rate.")
    if st.button("Generate 1,000 outcomes & find my option", type="primary", key="run_scenario_lab"):
        if not ready or instrument_master is None or full_quotes is None:
            st.error("Angel One option market-data connection is unavailable.")
        else:
            symbol = "^NSEI" if underlying == "NIFTY" else "^NSEBANK"
            candles = load_data(symbol, "5d", "5m")
            if candles.empty:
                st.error("Yahoo Finance did not return usable 5-minute underlying candles.")
            else:
                market = market_snapshot()
                nifty = intraday_behavior("^NSEI")
                bank = intraday_behavior("^NSEBANK")
                read = market_read(market, nifty, bank)
                progress = st.progress(0, text="Initialising 1,000-path simulation…")
                status = st.empty()
                def on_progress(done, total):
                    progress.progress(int(done * 100 / total), text=f"Generating market paths: {done:,} / {total:,}")
                    status.caption(f"Computed {done:,} of {total:,} historical-return paths.")
                try:
                    paths, meta = generate_paths(candles, market, nifty, bank, read, 1000,
                                                  int(horizon), progress_callback=on_progress)
                    master = instrument_master()
                    master = master[master["exch_seg"].astype(str).str.upper().eq("NFO")].copy()
                    if "tick_size" not in master:
                        master["tick_size"] = 5
                    master["tick_size"] = pd.to_numeric(master["tick_size"], errors="coerce").fillna(5)
                    calls = _option_contracts(master, underlying, "CE", meta["spot"], expiry_choice)
                    puts = _option_contracts(master, underlying, "PE", meta["spot"], expiry_choice)
                    contracts = pd.concat([calls, puts], ignore_index=True).drop_duplicates("token").copy()
                    contracts["token"] = contracts["token"].astype(str)
                    quotes = full_quotes(contracts["token"].tolist(), st.session_state["angel_api"],
                                         st.session_state["angel_client"], st.session_state["angel_jwt"])
                    qdf = pd.DataFrame(quotes)
                    if qdf.empty or "symbolToken" not in qdf:
                        raise ValueError("Angel One returned no usable option quote rows.")
                    qdf["symbolToken"] = qdf["symbolToken"].astype(str)
                    quoted = contracts.merge(qdf, left_on="token", right_on="symbolToken", how="inner")
                    ranked, selected = evaluate_option_candidates(paths, meta["spot"], quoted,
                                                                   int(horizon), float(budget), float(deploy_pct))
                    st.session_state["scenario_result"] = {
                        "paths": paths, "meta": meta, "options": ranked, "selected_option": selected,
                        "underlying": underlying, "horizon": int(horizon), "budget": float(budget),
                    }
                    progress.progress(100, text="1,000 / 1,000 paths generated • option ranking complete")
                    status.success("Simulation and budget-aware option ranking completed.")
                except Exception as exc:
                    st.error(f"Option scenario engine stopped safely: {exc}")
    result = st.session_state.get("scenario_result")
    if not result:
        st.info("Enter your budget and connect Angel One market data, then generate the 1,000 scenarios.")
        return
    paths, meta = result["paths"], result["meta"]
    st.markdown("#### 1 · Creation of 1,000 market outcomes")
    st.metric("Scenarios generated", f"{len(paths):,} / 1,000")
    fig = go.Figure()
    x = list(range(paths.shape[1]))
    for i in range(min(180, len(paths))):
        fig.add_trace(go.Scatter(x=x, y=paths[i], mode="lines",
                                 line={"width": 1, "color": "rgba(80,150,220,0.13)"},
                                 showlegend=False, hoverinfo="skip"))
    median = np.median(paths, axis=0)
    p10, p90 = np.percentile(paths, [10, 90], axis=0)
    fig.add_trace(go.Scatter(x=x, y=p90, mode="lines", line={"width": 1, "dash": "dot"}, name="90th percentile"))
    fig.add_trace(go.Scatter(x=x, y=p10, mode="lines", line={"width": 1, "dash": "dot"},
                             name="10th percentile", fill="tonexty", fillcolor="rgba(59,130,246,0.08)"))
    fig.add_trace(go.Scatter(x=x, y=median, mode="lines", line={"width": 3}, name="Median path"))
    fig.add_hline(y=meta["spot"], line_dash="dash", annotation_text="Starting index level")
    fig.update_layout(height=420, margin={"l": 8, "r": 8, "t": 25, "b": 8},
                      xaxis_title="Future 5-minute candle", yaxis_title="Underlying index level",
                      template="plotly_dark", hovermode="x")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.caption(f"Spot {meta['spot']:,.2f} • Historical sample {meta['sample_count']} • 5m volatility {meta['volatility_pct_per_5m']:.3f}% • Candle {meta['last_candle']}")
    st.markdown("#### 2 · Market Research context")
    st.write("; ".join(meta["evidence"]) if meta["evidence"] else "No directional research adjustment was available.")
    st.caption(f"Bounded research bias: {meta['research_bias']:+.3f}. Headlines are not treated as causal price signals.")
    st.markdown("#### 3 · Option contract ranking")
    options = result["options"]
    table = options[["Option", "Entry LTP", "Suggested limit", "Expiry", "Lot size",
                     "Affordable lots", "Capital required", "Profit probability", "Expected return", "Score"]].copy()
    table["Profit probability"] = (table["Profit probability"] * 100).round(1).astype(str) + "%"
    table["Expected return"] = (table["Expected return"] * 100).round(1).astype(str) + "%"
    st.dataframe(table, use_container_width=True, hide_index=True)
    selected = result["selected_option"]
    if selected is None:
        st.warning("NO TRADE. No affordable option passed the positive expected-return and 55% simulated profitable-close checks.")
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
        st.caption(f"Expiry {selected['Expiry']} • Implied volatility {selected['Implied volatility']*100:.1f}% • Quote time {selected['Quote time']} • Horizon {result['horizon']*5} minutes")
        st.warning("Expected high is the 10th–90th percentile of each path's maximum option premium. Expected close is the 10th–90th percentile of option premium at the horizon. IV is held constant; real IV, spreads and liquidity can change these estimates.")
    st.download_button("Download option candidate ranking", options.to_csv(index=False),
                       "india_trading_option_candidates.csv", "text/csv")
    st.caption("A suggested limit is a paper-planning reference, not a guaranteed fill. Premium ranges are model estimates anchored to Angel One quotes. No broker orders are placed.")
