"""Windows-local persistence for per-account live execution audit ledgers.

The ledger contains broker order/position observations and must not be placed
on an ephemeral cloud host or synced/shared storage by this application.
"""
from __future__ import annotations

import hashlib
import os
import platform
from pathlib import Path
from typing import Mapping

from backend.execution_safety import ExecutionLedger


def local_execution_ledger_path(
    account_key: str,
    *,
    system: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Return a per-account Windows-local DB path without exposing the account ID."""
    operating_system = platform.system() if system is None else system
    env = os.environ if environ is None else environ
    if operating_system != "Windows":
        raise RuntimeError("Persistent live-execution storage is restricted to the local Windows app.")
    local_app_data = str(env.get("LOCALAPPDATA", "")).strip()
    if not local_app_data:
        raise RuntimeError("Windows LOCALAPPDATA is unavailable; refusing ephemeral storage.")
    if not isinstance(account_key, str) or not account_key.strip():
        raise ValueError("A broker account scope is required for isolated local storage.")
    root = Path(local_app_data).expanduser()
    if not root.is_absolute():
        raise RuntimeError("LOCALAPPDATA must be an absolute local path.")
    account_scope = hashlib.sha256(account_key.strip().upper().encode("utf-8")).hexdigest()[:16]
    return root / "IndiaTradingDesk" / "accounts" / account_scope / "execution.sqlite3"


def open_local_execution_ledger(
    account_key: str,
    *,
    system: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> ExecutionLedger:
    """Open the account-isolated durable ledger only on the user's Windows PC."""
    return ExecutionLedger(
        local_execution_ledger_path(account_key, system=system, environ=environ)
    )
