# Backend-first F&O architecture

The backend is the single source of truth for F&O decisions. Streamlit is intended to become a presentation/control client, not the owner of trading decisions or risk policy.

## Decision pipeline

1. Market-data adapters retrieve underlying candles, option contracts and quotes.
2. Data-quality gates validate contract identity, verified lot size, timestamps and session.
3. Analysis calculates multi-timeframe trend, momentum, volatility, VWAP, support/resistance and market-research context.
4. Scenario simulation estimates outcome distributions and option-premium sensitivity.
5. The decision gate emits BUY_CE, BUY_PE or NO_TRADE with reasons.
6. An independent risk gate validates budget, lot count, open-position limit, quote freshness and market session.
7. A paper execution adapter may submit a virtual-money order only after order/fill lifecycle fields are verified.
8. Reconciliation and durable storage record orders, fills, positions, exits and P&L.

## Safety invariants

- Paper trading only. No live-money broker order adapter is permitted.
- Default personal simulation capital is ₹1,500; backend policy rejects a higher value.
- Maximum premium deployment is 90% (₹1,350 at the default capital).
- One open position and one lot per entry until a validated history supports a deliberate policy change.
- No assumed/fallback lot size for automated decisions.
- A local API fetch timestamp is not an exchange timestamp. Automated entry is blocked until exchange-time freshness can be independently verified. Unknown or unvalidated position state also blocks entry; do not assume a flat account.
- Missing, stale, conflicting or malformed inputs result in NO_TRADE.
- HTTP order acceptance is not a fill. No retry after uncertain submission; reconcile first.

## Migration plan

The backend now contains UI-independent market-data, technical-analysis, scenario-generation, risk, decision and F&O orchestration modules. The Streamlit Scenario Lab now calls the central F&O orchestrator, which invokes backend technical-analysis, scenario-generation, option-ranking and risk services. MegaBull instrument/LTP reads are routed through the backend market-data adapter. The MegaBull CSV contains symbol/name/token only, so the Scenario Lab separately fetches NSE's public `fo_mktlots.csv` for expiry-specific index-option lot sizes. Index-option tick size is taken as ₹0.05 from NSE contract rules. If NSE reference data is unavailable or the selected expiry is absent, candidates are rejected rather than assigned a guessed lot. Candidate ranking requires contract lot/tick specifications from the instrument master; no guessed lot-size or tick-size fallback is allowed. Subsequent stages move market-data adapters, option-contract selection, analysis, scenario generation, paper execution and durable storage behind service interfaces, then convert Streamlit pages to clients. Do not remove existing UI or ledgers until parity tests and migration checks pass.

## Market-data provider decision (14 December 2026)

### Angel One SmartAPI registration blocker

The Angel One SmartAPI application form shown to the project owner requires a **Primary Static IP** even for the intended read-only data use. A SmartAPI moderator stated on 7 October 2026 that Angel One applies this condition across all SmartAPI application types, including data-only apps. This is Angel One's stated access condition; do not interpret it as proof that every broker must impose the same condition for every read-only endpoint.

Project decision:
- Do not purchase a static IP, rent a VPS, use a VPN exit IP, or enter an IP that is not genuinely assigned and stable.
- Keep `backend/angel_websocket.py` and its local smoke test as an optional adapter, but mark Angel One as **not connected / not qualified** until the owner can legitimately register a static IP or Angel One changes its data-only access policy.
- Never request the owner's API key, PIN, TOTP secret, JWT or feed token in chat.
- Do not let the presence of the Angel adapter imply that live data is connected.

### Current provider capability boundaries

| Provider | Current use | Entry authorization |
|---|---|---|
| MegaBull REST LTP | Existing read-only quote/instrument source | Not qualified: LTP response has no verified exchange timestamp |
| Yahoo Finance | Research/context and historical analysis where available | Not qualified for exchange-time-sensitive entries |
| Angel One SmartAPI | Adapter and local test only; registration blocked by Primary Static IP requirement | Not qualified / disconnected |
| Other providers | Not integrated | Not qualified until terms, access, timestamp semantics and F&O coverage are tested |

A displayed price is not automatically an executable quote. A local fetch time is not an exchange timestamp. Delayed or incomplete data may support clearly labelled research, but must not unlock paper entries that depend on verified live option quotes.

### Next provider evaluation

ICICI Direct's official Breeze material advertises no-cost API access for its customers, live streaming OHLC, option-chain data and historical F&O data. It also documents static-IP requirements for API order traffic and daily manual session-token generation. This is a **candidate for read-only evaluation only**, not an approved replacement: first verify that a data-only app can actually be created without a static IP, that the user is an eligible ICICI Direct customer, and that its option quotes expose usable exchange timestamps and bid/ask data. Do not add Breeze credentials or an order adapter to this project before those checks.

Useful official references:
- Angel One SmartAPI forum clarification (7 October 2026): https://smartapi.angelone.in/smartapi/forum/topic/5671/asking-for-static-ip-for-getting-api-for-historical-data/12
- ICICI Direct Breeze overview and FAQs: https://www.icicidirect.com/futures-and-options/api/breeze
- ICICI Direct Breeze API reference: https://api.icicidirect.com/breezeapi/documents/index.html

## Hosting caveat

A backend package is not itself an always-on worker. Streamlit Community Cloud can hibernate, and local files are not durable storage. A separate worker and persistent database require a hosting/storage decision. Keep early migration compatible with the existing free deployment; do not claim continuous background operation where the host cannot provide it.

## Unattended paper operation: current status

**Not approved for unattended entries yet.** The new `backend.unattended` module is a fail-closed readiness policy, not an order runner. It requires all of the following before a separate worker may consider a new paper entry:

- Paper-only mode and the ₹1,500 capital / 90% deployment ceiling.
- Independently verified exchange timestamps; option quote age at most 30 seconds and underlying signal age at most 6 minutes.
- Verified position and order snapshots, with no unknown positions or pending/uncertain orders.
- Verified current NSE session and holiday/special-session calendar.
- Durable trade storage that survives process and host restarts.
- An exclusive single-worker lock and an inactive kill switch.

The legacy Streamlit Auto Paper page currently uses Yahoo 5-minute underlying candles. Yahoo is not a verified exchange-timestamped signal feed, so new entries are deliberately blocked there. A valid Angel One option quote can still be used to manage an already-open simulated option position; a failed quote must never be treated as an exit fill.

The MegaBull LTP adapter currently has no exchange timestamp, and the exact MegaBull order/position response schemas have not yet been validated. Therefore the MegaBull central engine remains fail-closed for unattended entry. Do not infer a flat position from an unknown response, and do not retry an uncertain order submission.

A continuously running worker is not hosted by Streamlit Community Cloud. A local Windows worker can be evaluated after the feed, calendar, schema, durable ledger, crash recovery, monitoring and kill-switch stages are complete. Until then, unattended mode must remain disabled.