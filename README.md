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

## Interface

The app now opens directly into one compact **Automatic F&O** workspace. The old Dashboard, Scanner, Scenario Lab, calculators and research pages remain in the repository as legacy/reference code but are not exposed in the main interface.

The visible workspace contains:
- Angel One read-only market-data login.
- Searchable NIFTY and BANKNIFTY index-option contracts from the current broker instrument master.
- One selected contract, with its expiry, strike and broker lot size.
- Market-feed start/stop and exchange-tick freshness display.
- Automatic paper-mode start/pause.
- Paper balance, realised P&L, daily P&L, open position and trade history.

Strategy calculations, option selection, risk checks, paper ledger and account summaries live in `backend/auto_fno.py`. `fno_auto.py` is the thin presentation layer. The backend owns the ₹1,500 capital ceiling, 90% deployment cap, one-position limit, one-lot entry, 0.5% per-trade risk default and 2% daily loss stop; these are not editable in the interface.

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

The compact Automatic F&O workspace uses the adapter to subscribe to the selected index and option contract. The stream is session-scoped, has no automatic reconnect, and is not an unattended worker. Streamlit Community Cloud should not be treated as an always-on socket host. The stream has a 1,000 token/mode subscription quota per session. Never log or commit API keys, client codes, JWT tokens, feed tokens, MPINs or TOTPs.

Angel One SmartAPI forum guidance dated 7 October 2026 states that the broker applies registered static-IP requirements across SmartAPI app types, including data-only access, even though the NSE framework mandates static IP for API order placement. A changing mobile-data IP may therefore prevent even read-only API access. Confirm the current requirement in the account-specific SmartAPI dashboard. The current project is read-only and does not call order, GTT, modify or cancel endpoints.

### Remembered Angel One connection

- On Windows, the app can save the API key, client code, MPIN and TOTP setup secret in the native Windows Credential Manager through Python `keyring`; it does not write them to a plain-text file or SQLite.
- On a fresh local app session, it generates a current TOTP locally and requests a fresh Angel One login session. JWT and feed tokens remain in Streamlit session memory and are never stored in the credential vault.
- To link once, enter the API key, client code, MPIN and authenticator Base32 setup secret, then select **Remember securely on this Windows PC**. A rotating six-digit TOTP by itself cannot be remembered for future logins.
- On Streamlit Community Cloud, the app cannot access the user's Windows Credential Manager or write to deployment Secrets. For automatic reconnect there, configure `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_MPIN` and `ANGEL_TOTP_SECRET` in the app's Settings → Secrets. This is deployment-level secret storage, not per-user vault storage; do not use a shared public deployment for personal broker credentials.
- Use **Forget linked credentials** to remove the local vault record. If no native OS vault is available, remembering is refused rather than falling back to plaintext storage.

## Real-money trading status

A separate live-mode status panel is present, but **live broker order routing remains locked**. This build intentionally has no place-order, modify-order, cancel-order or GTT calls. Live execution must not be enabled until verified exchange-time strategy bars, official NSE session/holiday checks, broker positions and pending-order reconciliation, durable order/fill storage, exclusive worker locking, crash recovery, independent kill switch, idempotent order handling, margin checks and validated risk controls are complete. The current strategy also has not passed end-to-end paper validation. The existing automatic engine remains paper-only.

## Angel One SmartAPI

The app connects to Angel One for read-only login, instrument-master lookup, WebSocket index/option ticks and FULL option quotes used to monitor simulated positions. It does not call place-order, modify-order, cancel-order or GTT endpoints. Session tokens remain in Streamlit session memory. Do not put MPIN, TOTP, JWT or feed tokens in GitHub or chat.

## Paper-trading safety

- The project is **paper-only**. Do not add live broker order endpoints.
- Automatic mode is simulated paper trading only. No broker order endpoint is called.
- New automatic entries are currently blocked because Yahoo historical candles are not verified exchange-time signal bars and the app does not independently verify NSE holiday/special-session status.
- The backend can continue monitoring an existing simulated option position only when a fresh Angel One option quote is available.
- Whole option lots must fit the ₹1,500 account and configured risk policy. Some index-option contracts may be unaffordable at this capital level; the engine must skip them rather than reduce safety checks.
- Costs, taxes and slippage may make real-world amounts higher.
- Simulated probabilities and projected paths are model outputs, not calibrated guarantees or investment advice.

## Persistence and uptime

Streamlit session state and the local SQLite paper ledger (`fno_paper.sqlite3`) may be reset when Community Cloud restarts or redeploys the app. The ledger is stored by `backend/auto_fno.py`; it is durable on a persistent local disk but not guaranteed durable on Streamlit Community Cloud. Export CSV ledgers regularly. The app's auto-refresh features work only while the relevant workspace is open; they do not run in the background after the browser closes or the app hibernates.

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
