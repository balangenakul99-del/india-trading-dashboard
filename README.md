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

## Angel One SmartAPI (read-only F&O data)

The F&O Desk includes an optional Angel One SmartAPI connector. It calls only:
- Login/session authentication
- The daily instrument master file
- FULL market quotes for selected NFO contract tokens
- Option Greeks and IV
- Broker PCR and OI-buildup analytics

The option-chain table is assembled by joining the instrument master to batched FULL quote responses; SmartAPI documentation does not describe a single native full option-chain endpoint. The current app fetches on-demand REST snapshots, not a continuously running WebSocket stream. Displayed-range PCR and highest displayed Call/Put OI strikes are limited to the selected strike window.

### Connecting safely
1. Create a SmartAPI application/API key in the Angel One SmartAPI developer portal and enable the market-data access needed for quotes/Greeks. Prefer a market-data-only key if the portal offers that key type.
2. In Streamlit Community Cloud, open the app's **Manage app → Settings → Secrets** and optionally add:
   `ANGEL_API_KEY = "your_api_key"`
3. Open **F&O Desk → Angel One Live Data**. Enter your client code, MPIN and current 6-digit TOTP directly in the app's login form.
4. Do not send API keys, MPINs, TOTP codes, JWTs or feed tokens in chat, GitHub issues, source files or screenshots.

The app keeps the API key and session tokens in Streamlit session memory; MPIN and TOTP are not written to a file. Disconnect the session when finished. Streamlit Community Cloud is a shared hosted environment and its outbound IP may not suit every SmartAPI account/configuration. If authentication or broker network policy blocks the hosted app, use a local Windows-hosted deployment for the broker connection rather than disabling security controls.

### Paper-trading safeguards
- Paper trades can be created from a fetched option-chain snapshot and linked positions can be marked when a new snapshot is fetched.
- Paper trades are simulations only; no broker order endpoints are called.
- Session storage is temporary. Download the paper journal regularly.
- Verify quotes, expiry, lot size, tick size and timestamps with Angel One before using the figures for decisions.

## Yahoo Finance market data and refresh behaviour

The Dashboard and F&O Desk show Yahoo Finance index snapshots (NIFTY 50, BANK NIFTY and SENSEX) and the Dashboard supports an NSE-symbol 1-minute chart. Streamlit refreshes these displayed sections every 30 seconds while the page is open. The app polls Yahoo Finance on that cadence, with a short cache to reduce repeat requests; this does **not** guarantee a new Yahoo quote every 30 seconds or exchange-grade streaming. Yahoo's published exchange coverage lists NSE (.NS) as real-time, but individual instruments and yfinance responses can vary. Treat the returned timestamp as authoritative and do not use this feed as an execution price. Yahoo's terms state that its data is informational and not intended for trading or investing; do not redistribute Yahoo data. See Yahoo's [exchange coverage and delay information](https://in.help.yahoo.com/kb/SLN2310.html).

Yahoo/yfinance is not a dependable complete NSE F&O option-chain/OI feed. The app therefore does not fabricate option premiums, OI, PCR, or Greeks from index prices. Use a timestamped permitted snapshot/import for option-chain analysis. All trades remain paper-only.

## Automatic F&O paper engine

The F&O Desk includes an **AI Auto Paper** workspace:
- Free 5-minute Yahoo Finance index data drives a transparent EMA 9/21 crossover research strategy.
- The automated options mode currently supports NIFTY and BANKNIFTY index options. It uses Angel One SmartAPI read-only FULL quotes for actual NFO option-contract premiums, with Yahoo Finance 5-minute underlying candles for EMA signals. Yahoo is not used as the option-premium source.
- Options are BUY-only (bullish signal buys nearest-ATM CE; bearish signal buys nearest-ATM PE), one lot at a time, with premium-funded risk, 30% premium stop, 50% premium target, estimated costs, stale-quote rejection and end-of-day/expiry-day square-off.
- Risk sizing is capped by the configured risk budget and available virtual balance. The current option engine uses Angel One's current instrument master for strike, expiry, token and lot size.
- A research-only Random Forest evaluation becomes available after at least 50 closed trades. It is not allowed to control entries.
- SQLite records persist across ordinary reruns, but Streamlit Community Cloud storage can be reset when the service restarts/redeploys. Download the CSV ledger regularly.

The engine runs only while the F&O Desk workspace is open and Streamlit is refreshing it. It is **not** an always-on server process; a sleeping app, missing Yahoo data, or a stale quote pauses new decisions. An Angel One SmartAPI session is required for option quotes; static IP is required for API order execution, not for the read-only market-data endpoints used here. No broker order-placement endpoints are present in this engine. The Angel One session must be connected in the Angel One Live Data tab before option simulation can run.
