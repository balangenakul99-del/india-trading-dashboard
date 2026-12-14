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

## Hosting caveat

A backend package is not itself an always-on worker. Streamlit Community Cloud can hibernate, and local files are not durable storage. A separate worker and persistent database require a hosting/storage decision. Keep early migration compatible with the existing free deployment; do not claim continuous background operation where the host cannot provide it.
