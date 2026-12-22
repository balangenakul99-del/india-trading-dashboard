# Local execution-worker guard (Stage 2 integration)

## Scope

The local worker guard now has a narrow integration factory for the Angel One
coordinator's read-only account reconciliation. It remains an idle supervisor,
not an unattended trading runner. It cannot submit, modify, or cancel orders.

## Safety behavior

- Uses an OS file lock beside the Windows-local, account-scoped SQLite ledger.
  The operating system releases the lock when the process exits or crashes.
- `create_angel_one_execution_worker(ledger=..., coordinator=...)` wires only
  `coordinator.reconcile_broker_state(account_api=coordinator.account_api)`.
  It requires a configured read-only account API and reconciliation method.
- Requires a timezone-aware broker snapshot timestamp no more than 30 seconds
  old (configurable), no more than two seconds in the future, zero open NFO
  positions, zero pending NFO orders, no manual-review items, and no unresolved
  local ledger intents before reporting `READY_IDLE`.
- Position/order counts must be non-negative integers; booleans and numeric
  strings are rejected rather than coerced.
- Blocks startup on stale, malformed, incomplete, or failed reconciliation.
- Reads the persistent SQLite kill switch on startup and every explicit
  `refresh()`; it never turns the switch off.
- Reports `can_submit_orders: false` in every state. No strategy callback or
  order adapter is accepted by this class.
- `refresh()` while stopped does not acquire the worker lock or imply readiness.
- A paused worker may retain its lock so another process cannot start and
  compete for the same account. Call `stop()` to release it cleanly.

## Local usage

The factory creates a supervisor but does not start it:

```python
from backend.execution_runtime import create_angel_one_execution_worker

worker = create_angel_one_execution_worker(
    ledger=execution_ledger,
    coordinator=live_execution_coordinator,
)
status = worker.start()  # performs read-only reconciliation first
# Call worker.refresh() only from an explicitly supervised lifecycle.
# Always call worker.stop() when shutting down normally.
```

The application must construct `execution_ledger` and
`live_execution_coordinator` from its existing authenticated session; do not
place API keys, JWTs, TOTP seeds, or other credentials in this module.

## Recovery and limitations

- A process crash releases the OS lock. On restart, the next explicit
  `start()` runs broker reconciliation again before any idle-ready state.
- A lost or ambiguous broker submission remains a manual reconciliation issue;
  the factory does not retry or infer broker order IDs.
- The factory is not yet wired to a Streamlit-managed background process or a
  Windows service/task. Streamlit reruns are not a safe worker lifecycle.
- No continuous strategy loop, automated order submission, OCO/target
  management, or broker end-to-end live-account validation is delivered.
- The SQLite ledger is not application-encrypted. Keep it on the local PC,
  exclude it from cloud sync, and protect the Windows account/device.

Live order routing remains disabled. This stage does not authorize real-money
orders.


## Supervised process loop

`backend.worker_process.run_worker_process(worker, ...)` provides a small
process-level loop for a host that has already constructed the authenticated
read-only worker. It starts once, performs read-only reconciliation every
1–60 seconds (default 5 seconds), reports status through an optional callback,
and releases the lock on graceful stop. A failed refresh exits with status 2.
It has no strategy or order-submission callback.

This is a lifecycle primitive, **not yet a ready-to-run Windows service or
standalone command**. The repository does not yet have a safe, independent
worker bootstrap that creates an Angel One authenticated session outside the
Streamlit process. Do not copy credentials into environment files or command
lines to work around this. The next integration must reuse the OS credential
vault and explicit login flow, and must be tested without placing orders.
