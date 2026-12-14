"""Streamlit presentation adapter for backend technical analysis."""
import plotly.graph_objects as go
import streamlit as st
from backend.technical_analysis import analyze_market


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
    for col in ("EMA 9", "EMA 21", "EMA 50", "VWAP"):
        if frame[col].notna().any():
            fig.add_trace(go.Scatter(x=frame.index, y=frame[col], mode="lines", name=col, line={"width": 1.5}))
    fig.add_hline(y=result["support"], line_dash="dot", annotation_text="Recent support zone")
    fig.add_hline(y=result["resistance"], line_dash="dot", annotation_text="Recent resistance zone")
    fig.update_layout(height=460, template="plotly_dark", margin={"l": 8, "r": 8, "t": 28, "b": 8}, xaxis_rangeslider_visible=False, hovermode="x unified")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.caption("Rule-based OHLCV analysis, not visual chart recognition. Support/resistance are recent-window extrema; indicators are not predictive guarantees.")
