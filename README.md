# India Trading Desk

A responsive Streamlit web app for Indian-market research, opening-range breakout monitoring, risk sizing, historical replay and paper-trade journaling.

## Run locally

Python 3.10+ is recommended.

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

## Deploy free with Streamlit Community Cloud

1. Open https://share.streamlit.io/ and sign in with GitHub.
2. Choose **New app** and select this repository.
3. Set branch to `main`, main file to `app.py`.
4. Deploy. The app URL will be shareable and responsive on Android.

## Included workspaces

- Dashboard: NIFTY 50, BANK NIFTY and SENSEX overview.
- Market Scanner: user-supplied NSE watchlist and opening-range status.
- F&O Desk: futures exposure/risk calculator, editable manual option-chain snapshot, approximate Black–Scholes Greeks, multi-leg option expiry payoff builder, and session-only F&O paper positions.
- Entry & Exit: opening-range levels and illustrative stop/target.
- Time Machine: available Yahoo 5-minute history replay and bootstrap summary.
- Risk Manager: position sizing by capital and risk budget.
- Paper Trader: session-only simulated journal.
- Alerts: manual price-condition check.
- Market Research: evidence checklist and downloadable notes.

## Important limitations

- Research and simulation only. There is no broker integration and no live order placement.
- Yahoo Finance data can be delayed, incomplete, rate-limited or unavailable. Intraday history is limited.
- The scanner checks only symbols entered by the user; it is not a full-market NSE scan.
- The F&O workspace does not fetch a verified live NSE derivatives feed. Option-chain values, option premiums, lot sizes and futures margin inputs are manually entered. Black–Scholes Greeks are approximate estimates, and the payoff builder models expiry payoff before costs and taxes.
- The Time Machine uses a simple long-only opening-range breakout model. Bootstrap results resample observed trades and are not independent market observations.
- Paper-trade records are stored in Streamlit session state and may disappear when the app restarts or sleeps. Download the CSV journal to keep a copy.
- Alerts are checked on demand; they do not run in the background or send push notifications.
- Validate all calculations, costs, taxes, liquidity and exchange rules independently before using any trading decision.

This project is not investment advice.
