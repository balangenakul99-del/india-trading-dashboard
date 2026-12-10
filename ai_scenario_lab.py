import time
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st


def _research_bias(market, nifty, bank, read):
    """Small, bounded drift adjustment from observable Market Research proxies."""
    score = 0.0
    evidence = []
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
    """Bootstrap historical 5m returns into 1,000 forward index-price paths."""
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
    # Drift is intentionally bounded and small relative to the observed volatility.
    empirical_drift = float(np.median(returns))
    vol = float(np.std(returns, ddof=1))
    if not np.isfinite(vol) or vol <= 0:
        raise ValueError("Historical volatility is not usable.")
    adjusted_drift = empirical_drift + bias * vol * 0.12
    rng = np.random.default_rng(seed)
    paths = np.empty((scenario_count, horizon_bars + 1), dtype=float)
    paths[:, 0] = spot
    batch = 100
    for start in range(0, scenario_count, batch):
        end = min(start + batch, scenario_count)
        sampled = rng.choice(returns, size=(end-start, horizon_bars), replace=True)
        # Preserve empirically observed return tails; research bias shifts the centre only.
        sampled = sampled - empirical_drift + adjusted_drift
        paths[start:end, 1:] = spot * np.exp(np.cumsum(sampled, axis=1))
        if progress_callback:
            progress_callback(end, scenario_count)
    meta = {
        "spot": spot, "volatility_pct_per_5m": vol * 100,
        "research_bias": bias, "evidence": evidence,
        "sample_count": len(returns), "last_candle": str(close.index[-1]),
    }
    return paths, meta


def evaluate_paths(paths, spot, target_pct=0.35, stop_pct=0.25):
    """Compare long, short and no-trade outcomes on underlying points, not option premiums."""
    rows = []
    horizon = paths.shape[1] - 1
    for side in ("BULLISH", "BEARISH"):
        if side == "BULLISH":
            target, stop = spot * (1 + target_pct/100), spot * (1 - stop_pct/100)
            target_hit = paths[:, 1:] >= target
            stop_hit = paths[:, 1:] <= stop
            signed_terminal = paths[:, -1] - spot
        else:
            target, stop = spot * (1 - target_pct/100), spot * (1 + stop_pct/100)
            target_hit = paths[:, 1:] <= target
            stop_hit = paths[:, 1:] >= stop
            signed_terminal = spot - paths[:, -1]
        target_first = np.zeros(len(paths), dtype=bool)
        stop_first = np.zeros(len(paths), dtype=bool)
        for i in range(len(paths)):
            th = np.flatnonzero(target_hit[i])
            sh = np.flatnonzero(stop_hit[i])
            ti = int(th[0]) if len(th) else horizon + 1
            si = int(sh[0]) if len(sh) else horizon + 1
            target_first[i] = ti < si and ti <= horizon
            stop_first[i] = si < ti and si <= horizon
        outcome = signed_terminal.copy()
        outcome[target_first] = abs(target - spot)
        outcome[stop_first] = -abs(spot - stop)
        target_prob = float(target_first.mean())
        stop_prob = float(stop_first.mean())
        timeout_prob = max(0.0, 1.0 - target_prob - stop_prob)
        expected_points = float(outcome.mean())
        risk_points = abs(spot-stop)
        expected_r = expected_points / risk_points if risk_points else 0.0
        # Conservative feasibility score: expected R with a penalty for stop frequency.
        score = expected_r - 0.35 * stop_prob
        rows.append({
            "Candidate": side, "Target probability": target_prob,
            "Stop probability": stop_prob, "No touch": timeout_prob,
            "Expected points": expected_points, "Expected R": expected_r,
            "Feasibility score": score, "Target": target, "Stop": stop,
        })
    rows.append({
        "Candidate": "NO TRADE", "Target probability": 0.0,
        "Stop probability": 0.0, "No touch": 1.0,
        "Expected points": 0.0, "Expected R": 0.0,
        "Feasibility score": 0.0, "Target": spot, "Stop": spot,
    })
    results = pd.DataFrame(rows).sort_values("Feasibility score", ascending=False).reset_index(drop=True)
    best = results.iloc[0]
    # Do not force a directional trade when expected edge is not positive.
    if best["Candidate"] != "NO TRADE" and (
        best["Expected R"] <= 0 or best["Target probability"] <= best["Stop probability"]
    ):
        best = results[results["Candidate"] == "NO TRADE"].iloc[0]
    return results, best.to_dict()


def page_scenario_lab(load_data, market_snapshot, intraday_behavior, market_read):
    st.subheader("AI Scenario Lab")
    st.caption("1,000 historical-return simulations • Market Research context • probability ranking • paper-only")
    st.warning("These are model-generated index-price paths, not 1,000 independent forecasts. Historical returns do not guarantee future outcomes. Option premiums, IV changes, Greeks, slippage and brokerage are not modelled here.")
    col1, col2, col3 = st.columns(3)
    with col1:
        underlying = st.selectbox("Underlying", ["NIFTY 50", "BANK NIFTY"], key="scenario_underlying")
    with col2:
        horizon = st.selectbox("Simulation horizon", [6, 12, 18, 24], index=1,
                               format_func=lambda x: f"{x*5} minutes ({x} × 5m candles)",
                               key="scenario_horizon")
    with col3:
        target_pct = st.number_input("Target distance (%)", min_value=0.05, max_value=3.0,
                                     value=0.35, step=0.05, key="scenario_target")
        stop_pct = st.number_input("Stop distance (%)", min_value=0.05, max_value=3.0,
                                   value=0.25, step=0.05, key="scenario_stop")
    st.caption("The target and stop are underlying-index percentage distances used to compare directional scenarios. They are not option-premium levels.")
    symbol = "^NSEI" if underlying == "NIFTY 50" else "^NSEBANK"
    if st.button("Generate 1,000 possible outcomes", type="primary", key="run_scenario_lab"):
        candles = load_data(symbol, "5d", "5m")
        if candles.empty:
            st.error("Yahoo Finance did not return usable 5-minute candles. No scenarios were generated.")
        else:
            market = market_snapshot()
            nifty = intraday_behavior("^NSEI")
            bank = intraday_behavior("^NSEBANK")
            read = market_read(market, nifty, bank)
            bar = st.progress(0, text="Initialising scenario engine…")
            status = st.empty()
            def update_progress(done, total):
                pct = int(done * 100 / total)
                bar.progress(pct, text=f"Generating and evaluating market paths: {done:,} / {total:,}")
                status.caption(f"Computed {done:,} of {total:,} scenarios using sampled historical 5-minute returns.")
            try:
                paths, meta = generate_paths(
                    candles, market, nifty, bank, read, 1000, int(horizon),
                    progress_callback=update_progress,
                )
                outcomes, selected = evaluate_paths(paths, meta["spot"], float(target_pct), float(stop_pct))
                st.session_state["scenario_result"] = {
                    "paths": paths, "meta": meta, "outcomes": outcomes,
                    "selected": selected, "underlying": underlying,
                    "horizon": int(horizon), "target_pct": float(target_pct),
                    "stop_pct": float(stop_pct),
                }
                bar.progress(100, text="1,000 / 1,000 scenarios generated • ranking complete")
                status.success("Simulation complete. The selected outcome is based on the computed scenario set.")
            except Exception as exc:
                st.error(f"Scenario engine stopped safely: {exc}")
    result = st.session_state.get("scenario_result")
    if not result:
        st.info("Generate a simulation to see all 1,000 paths and the ranked outcome.")
        return
    paths = result["paths"]
    meta = result["meta"]
    outcomes = result["outcomes"]
    selected = result["selected"]
    st.divider()
    st.markdown("#### Scenario creation")
    st.metric("Scenarios generated", f"{len(paths):,} / 1,000")
    # Plot a representative sample of the actual generated paths for legibility.
    fig = go.Figure()
    x = list(range(paths.shape[1]))
    for i in range(min(180, len(paths))):
        fig.add_trace(go.Scatter(x=x, y=paths[i], mode="lines",
                                 line={"width": 1, "color": "rgba(80,150,220,0.13)"},
                                 opacity=0.65, showlegend=False, hoverinfo="skip"))
    median = np.median(paths, axis=0)
    p10, p90 = np.percentile(paths, [10, 90], axis=0)
    fig.add_trace(go.Scatter(x=x, y=p90, mode="lines", line={"width": 1, "dash": "dot"},
                             name="90th percentile"))
    fig.add_trace(go.Scatter(x=x, y=p10, mode="lines", line={"width": 1, "dash": "dot"},
                             name="10th percentile", fill="tonexty", fillcolor="rgba(59,130,246,0.08)"))
    fig.add_trace(go.Scatter(x=x, y=median, mode="lines", line={"width": 3},
                             name="Median path"))
    fig.add_hline(y=meta["spot"], line_dash="dash", annotation_text="Starting index level")
    fig.update_layout(height=430, margin={"l": 8, "r": 8, "t": 30, "b": 8},
                      xaxis_title="Future 5-minute candle", yaxis_title="Underlying index level",
                      template="plotly_dark", hovermode="x")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.caption(f"Starting level: {meta['spot']:,.2f} • Historical sample: {meta['sample_count']} returns • Observed 5m volatility: {meta['volatility_pct_per_5m']:.3f}% • Latest candle: {meta['last_candle']}")
    st.markdown("#### Market Research inputs")
    st.write("Research adjustment is deliberately bounded. " + ("; ".join(meta["evidence"]) if meta["evidence"] else "No directional research evidence was available; historical drift was used without a directional adjustment."))
    st.caption(f"Bounded directional adjustment: {meta['research_bias']:+.3f}. The model does not interpret headlines as causal price signals.")
    st.divider()
    st.markdown("#### Outcome ranking and selection")
    display = outcomes.copy()
    for col in ["Target probability", "Stop probability", "No touch"]:
        display[col] = (display[col] * 100).round(1).astype(str) + "%"
    st.dataframe(display[["Candidate", "Target probability", "Stop probability", "No touch",
                          "Expected points", "Expected R", "Feasibility score"]],
                 use_container_width=True, hide_index=True)
    if selected["Candidate"] == "NO TRADE":
        st.warning("NO TRADE selected. No directional candidate passed the expected-edge and target-vs-stop probability checks.")
    else:
        st.success(f"Selected candidate: {selected['Candidate']} • {selected['Target probability']*100:.1f}% simulated target-first probability")
    a, b, c, d = st.columns(4)
    a.metric("Selected outcome", selected["Candidate"])
    b.metric("Expected points", f"{selected['Expected points']:+.2f}")
    c.metric("Expected R", f"{selected['Expected R']:+.2f}R")
    d.metric("Feasibility score", f"{selected['Feasibility score']:+.3f}")
    st.write(f"Illustrative index levels — target: **{selected['Target']:,.2f}** · stop: **{selected['Stop']:,.2f}**")
    st.download_button("Download all scenario paths (CSV)",
                       pd.DataFrame(paths).to_csv(index=False),
                       "india_trading_1000_scenarios.csv", "text/csv")
    st.download_button("Download scenario ranking (CSV)",
                       outcomes.to_csv(index=False),
                       "india_trading_scenario_ranking.csv", "text/csv")
    st.caption("The chart displays a representative subset of actual paths for readability; all 1,000 paths are retained and included in the CSV. This first release is a research prototype, not a validated forecasting model or a trade recommendation.")
