# India Trading Desk

A Streamlit workspace for NSE F&O research, Angel One market data, and the staged development of a real-money execution system.

## Current live-trading status

**Live order routing is disabled. Do not use this build for real-money trading.**

The live-execution foundation currently includes:

- Read-only Angel One order-book, trade-book, positions and RMS access through the configured Zero IP route.
- Static IPv6 egress verification before broker order actions.
- A durable execution ledger with idempotency keys, atomic reservation of the single unresolved-order slot (including CREATED intents), restart recovery that safely abandons an intent proven never to have reached broker submission, an emergency new-entry kill switch and explicit state transitions. Risk-reducing SELL exits, protective stops and cancellation remain available while new BUY entries are locked.
- One-lot NFO BUY-to-open LIMIT order construction with a ₹1,000–₹2,000 budget ceiling and 90% deployment cap.
- SELL-to-close only when a fresh broker snapshot confirms a matching long NFO position.
- Guarded LIMIT-order modification and cancellation.
- Broker-hosted NFO STOPLOSS_LIMIT SELL order construction for a verified long position, with STOPLOSS-variety cancellation.
- Broker reconciliation that preserves partial fills, allows a verified risk-reducing exit/protective stop against the filled position, closes the partial-fill lifecycle only after a fresh broker snapshot confirms the position is flat, and never retries uncertain submissions.
- A fail-closed NSE F&O regular-session calendar for 2026; unsupported years and special sessions are blocked.

The following are still required before live trading can be enabled:

- Connect the Angel One stream research output to a supervised execution worker.
- Complete the protective-order lifecycle and target/OCO management. A broker-hosted NFO STOPLOSS_LIMIT builder exists, but is not yet wired into the UI or validated against the live account. A stop-loss-limit can remain unfilled if the market gaps through its limit price; it is not a guaranteed exit.
- Include brokerage, statutory charges, spread and slippage in the risk model.
- Complete crash/restart recovery and single-worker locking tests.
- Verify the registered static-IP route, account configuration, contract master and order behaviour against the user's live Angel One account.
- Complete an end-to-end validation with the user before any live order is enabled.

**No real-money order has been submitted by this application.** The visible F&O workspace is a readiness and market-monitoring interface; it does not expose an order button yet.

## Main workspaces

- **Dashboard** — market overview and research.
- **F&O Desk** — futures, option-chain analysis, Greeks and strategy payoff.
- **Live F&O Execution** — Angel One session, live feed, read-only account snapshot and execution-readiness checks.
- **AI Scenario Lab** — Angel One stream-backed candidate research, scenario analysis and supplementary MegaBull/Yahoo context.
- **Market Research / Risk Manager** — supporting research and risk context.

The former paper-trading tabs and virtual-order submission controls have been removed from the visible product. Legacy paper-trading modules and historical records remain in the repository for audit and rollback; they are not the target execution path.

## Data sources

- **Angel One SmartAPI** — authenticated market data and read-only account snapshots. Live order actions are behind the disabled execution gate.
- **Yahoo Finance** — supplementary historical candles and market context; not an authoritative option-premium feed.
- **MegaBull** — optional supplementary option-data research; it is not connected to live order execution.

Data freshness, exchange timestamps, contract-master provenance and broker account state must be checked before a live order can be considered.

## Local setup

Python 3.11+ is recommended.

```bash
pip install -r requirements.txt
streamlit run app.py
```

Keep credentials in Streamlit secrets or an approved local secret store. Never commit API keys, JWTs, TOTP seeds, proxy tokens or broker credentials.

Typical secret names used by the app include:

- `ANGEL_API_KEY`
- `ANGEL_CLIENT_CODE`
- `ANGEL_MPIN`
- `ANGEL_TOTP_SECRET`
- `ZEROIP_PROXY_TOKEN`
- `ZEROIP_IPV6`

Optional broker request-header overrides:

- `ANGEL_CLIENT_LOCAL_IP`
- `ANGEL_MAC_ADDRESS`

If these optional values are not supplied, the local runtime attempts to discover a local IP and stable hardware MAC. A host that cannot provide a stable MAC must be configured explicitly; the app fails closed.

## Safety principles

- No live routing by default.
- No automatic retry after an uncertain broker submission.
- An unknown order outcome must be reconciled against Angel One before another order is considered.
- BUY entries are limited to one verified lot and the configured budget.
- SELL orders must close an existing long NFO position; naked sells and overselling are blocked.
- Pending NFO orders or existing NFO positions block new entries.
- Static IPv6 egress must match the configured Angel One public-IP header.
- Account snapshots must be timezone-aware and fresh.
- The emergency kill switch blocks new entries and modifications. Explicit cancellation remains available as a risk-reducing action.
- New entries stop at 15:15 IST; risk-reducing exits remain available during the verified regular session.
- Unsupported exchange-calendar years and special sessions fail closed.

This software is not financial advice. F&O trading involves substantial risk and losses can exceed the amount expected from a simple premium-only estimate. Review broker charges, taxes, liquidity, slippage and regulatory requirements before enabling any live execution.


### Local execution audit ledger (read-only at this stage)

When the Streamlit app is running directly on Windows, the F&O workspace can
optionally reconcile Angel One order book, trade book, positions and RMS data
into `%LOCALAPPDATA%\\IndiaTradingDesk\\accounts\\<account-hash>\\execution.sqlite3`. The UI requires
explicit consent before saving these snapshots. The storage helper refuses
Linux/hosted runtimes and does not use ephemeral Streamlit Cloud storage. Each Angel One client account gets a separate database under a one-way hashed account scope; the raw client code is not used in the folder name.

The SQLite file contains financial account observations and is not application-
encrypted. Keep it inside the Windows user profile, protect the Windows account,
and do not upload or sync the database. No broker credentials or session tokens
are written to this database. This feature is read-only: it does not place,
modify or cancel orders, and it does not unlock live routing.
