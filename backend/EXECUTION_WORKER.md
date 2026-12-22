# Local execution-worker guard (Stage 1)

## Scope

The Stage 1 worker guard provides local process exclusivity and a fail-closed
startup/recovery boundary. It is deliberately **not** an unattended trading
runner and contains no broker order submission path.

## Safety behavior

- Uses an OS file lock beside the Windows-local, account-scoped SQLite ledger.
  The operating system releases the lock when the process exits or crashes.
- Requires a read-only broker reconciliation callback before reporting
  `READY_IDLE`.
- Blocks startup when reconciliation returns manual-review items, throws, or
  leaves unresolved ledger intents.
- Reads the persistent SQLite kill switch on startup and every explicit
  `refresh()`; it never turns the switch off.
- Reports `can_submit_orders: false` in every state. No strategy callback or
  order adapter is accepted by this class.
- A paused worker may retain its lock so another process cannot start and
  compete for the same account. Call `stop()` to release it cleanly.

## Integration contract

Construct `ExecutionWorkerSupervisor` with the account's
`ExecutionLedger` and a callback that invokes
`LiveExecutionCoordinator.reconcile_broker_state(account_api=...)`.
The callback must only read broker state. Do not pass an order-submission
function. Call `start()` before any future worker loop and call `refresh()`
before each future decision cycle. A future strategy/runner must independently
check that state is `READY_IDLE`; it must not infer readiness from lock
ownership alone.

## Not yet delivered

- No continuously running strategy loop or Windows service/task registration.
- No automatic order placement, modification, cancellation, or retry.
- No OCO/target management or protective-stop lifecycle.
- No broker end-to-end live-account validation.
- The SQLite ledger is not application-encrypted. Keep it on the local PC,
  exclude it from cloud sync, and protect the Windows account/device.

Live order routing remains disabled. This stage does not authorize real-money
orders.
