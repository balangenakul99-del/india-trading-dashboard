# India Trading Desk

A free-to-host Streamlit workspace for Indian-market research, technical analysis, F&O scenario modelling and **paper-only** trade tracking.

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

## Free deployment

1. Open https://share.streamlit.io/ and sign in with GitHub.
2. Select this repository, branch `main`, and main file `app.py`.
3. Deploy. GitHub pushes trigger Streamlit Community Cloud redeployment.

Streamlit Community Cloud is free but not always-on: apps can hibernate after 12 hours without traffic. A visitor can wake the app. The app also cannot run its page refresh loops while nobody has it open. See the [official app-management and hibernation documentation](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app).

## Workspaces

- **Dashboard** — NIFTY 50, BANK NIFTY and SENSEX snapshots, watchlist chart, session clock and optional MegaBull index LTP snapshots.
- **Market Scanner** — opening-range breakout scan for up to 25 user-entered NSE symbols; auto-refreshes while open.
- **F&O Desk** — futures calculator, manual option-chain editor, approximate Black–Scholes Greeks, multi-leg expiry payoff builder, session paper book, optional Angel One read-only market data and Angel One quote-backed paper engine.
- **Entry & Exit** — opening-range levels, illustrative stop/target and automatic refresh.
- **Time Machine** — historical 5-minute opening-range replay and bootstrap resampling of observed trades. This is historical research, not a live forecast.
- **AI Scenario Lab** — 1,000 historical-return scenario paths, multi-timeframe technical analysis, indicator-led reference path, MegaBull snapshot research, and an experimental Angel One stream-backed F&O panel that requires fresh exchange-timestamped index and subscribed NFO option ticks.
- **Risk Manager** — cash-share position sizing by capital and risk budget; default example capital is ₹1,500.
- **Paper Trader** — manual paper entries, automatic mark-to-market, simulated close when an observed Yahoo candle close crosses stop/target, and CSV export.
- **Alerts** — price-threshold monitor that checks every 15 seconds while the workspace is open.
- **Market Research** — index/sector proxies, intraday trend and momentum, RSS headlines, market-reaction context and conditional scenarios.

## Data sources and freshness

### Yahoo Finance

Yahoo Finance / yfinance provides index and NSE-symbol reference prices and historical intraday candles. The app caches most intraday candles for 20 seconds. Refreshing a screen every 15 seconds does not mean Yahoo publishes a new price every 15 seconds. Data may be delayed, incomplete, rate-limited or unavailable. It is not an exchange-grade streaming or execution feed.

### MegaBull

The AI Scenario Lab and Dashboard can use the user's MegaBull API key from Streamlit Secrets:

```toml
MEGABULL_API_KEY = "your_key"
```

The app reads this secret at runtime and does not print it. MegaBull's LTP endpoint returns a price but no exchange-feed timestamp; the app therefore labels the displayed time as the local API fetch time. These are REST snapshots, not verified zero-delay ticks or a WebSocket feed.

The Scenario Lab uses MegaBull instrument tokens and LTP snapshots to compare option contracts. It simulates option values with Black–Scholes and constant IV. It does not model the full IV surface, bid/ask spread, depth, queue position, slippage or guaranteed fills. A suggested limit derived from LTP is not an ask price.

### Run the local Angel One feed test (Windows)

1. Download/clone this repository to your Windows PC and ensure Python 3.10+ is installed.
2. Open the repository folder in File Explorer.
3. Open `tools` and double-click `run_angel_feed_test.bat`.
4. Enter your SmartAPI API key, Angel One client code, PIN and TOTP setup secret when prompted. Secret fields are hidden while typing. Do not paste these values into chat or commit them to GitHub.
5. The test subscribes to the NSE NIFTY 50 index token by default and runs for up to 45 seconds. Run it during NSE market hours to expect live ticks.

The tester installs dependencies from `requirements-angel-test.txt`, keeps credentials and session tokens in memory, and does not write them to disk. It only logs connection status, instrument token, LTP, exchange timestamp and local receive time. It contains no order-placement, modify, cancel or GTT calls. A successful login with no ticks is an incomplete feed test, not a pass. If you have a different instrument token, enter it when prompted; the initial tester uses NSE cash-market exchange type 1.

### Angel One SmartAPI WebSocket 2.0

The backend now includes `backend/angel_websocket.py`, a read-only WebSocket 2.0 protocol adapter. It validates subscription requests and parses documented LTP, QUOTE and SNAP_QUOTE binary packets, preserving Angel One's exchange timestamp separately from local receive time. FULL/SNAP_QUOTE data can include OI and best-five market depth.

The adapter is integrated into the Streamlit Angel One page for index and selected NFO option streaming. The AI Scenario Lab also has an experimental Angel One stream-backed analysis panel (`angel_stream_scenario.py`) that consumes the session tick cache through `backend/angel_feed_adapter.py`. It requires a fresh index tick and fresh, individually timestamp-verified option ticks; it uses the Angel One instrument master for lot/tick specifications. This panel is research-only and deliberately passes an unknown open-position count, so the F&O risk engine returns NO TRADE and cannot authorise an entry. The stream is session-scoped, has no automatic reconnect, and is not an unattended worker. Streamlit Community Cloud should not be treated as an always-on socket host. The stream has a 1,000 token/mode subscription quota per session. Never log or commit API keys, client codes, JWT tokens, feed tokens, MPINs or TOTPs.

Angel One SmartAPI forum guidance dated 7 October 2026 states that the broker applies registered static-IP requirements across SmartAPI app types, including data-only access, even though the NSE framework mandates static IP for API order placement. A changing mobile-data IP may therefore prevent even read-only API access. Confirm the current requirement in the account-specific SmartAPI dashboard. The current project is read-only and does not call order, GTT, modify or cancel endpoints.

### Angel One SmartAPI

The F&O Desk optionally connects to Angel One for read-only market data: login, instrument master, FULL quotes, option Greeks, PCR and OI buildup. It does not call Angel One place-order, modify-order or cancel-order endpoints. Session tokens remain in Streamlit session memory. Do not put MPIN, TOTP, JWT or feed tokens in GitHub or chat.

The separate Angel One stream-backed Scenario Lab panel combines fresh Angel One index/option ticks with Yahoo historical candles for research. It does not create paper or live orders. It runs only while the app session and stream are active; it is not an always-on process.

## Paper-trading safety

- The project is **paper-only**. Do not add live broker order endpoints.
- The Scenario Lab has a manually clicked, one-lot MegaBull virtual LIMIT-order acceptance test. This is not unattended automatic execution; acceptance is not proof of a fill.
- The order/position monitor is intended to reconcile the exact provider response schema before any automated order management is considered.
- The personal Scenario Lab budget is configured around ₹1,500 unless changed by the user. MegaBull's virtual account balance is not the user's personal budget.
- Whole option lots must fit the configured premium allocation. Costs, taxes and slippage may make the real-world amount higher.
- Simulated probabilities and projected paths are model outputs, not calibrated guarantees or investment advice.

## Persistence and uptime

Streamlit session state and the local SQLite file used by the Angel One paper engine may be reset when Community Cloud restarts or redeploys the app. Export CSV ledgers regularly. The app's auto-refresh features work only while the relevant workspace is open; they do not run in the background after the browser closes or the app hibernates.

## Limitations

- The scanner is a user watchlist, not a full-market NSE scan.
- Tracked-sector breadth is a small Yahoo sector-index proxy, not official NSE advances/declines.
- RSS headline classification uses keyword themes and does not prove causation or measure trader sentiment.
- The Time Machine uses a simple long-only opening-range breakout rule. Bootstrap resampling does not create new independent market observations.
- Technical analysis is rule-based OHLCV analysis, not visual chart recognition.
- The option scenario model assumes constant IV and simplified pricing; it does not include a full volatility surface or order-book/liquidity model.
- Stop/target exits in the generic Paper Trader are simulated at an observed candle close, not guaranteed stop-market fills.
- Auto-refresh is not background execution. No page refresh loop runs when the app is closed or sleeping.

This project is for research and education, not investment advice. Verify contract specifications, prices, lot sizes, expiry, liquidity, costs and exchange rules independently.
