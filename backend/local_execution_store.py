"""Windows-local persistence for the live execution audit ledger.

The ledger contains broker order/position observations and must not be placed
on an ephemeral cloud host or synced/shared storage by this application.
"""
from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Mapping

from backend.execution_safety import ExecutionLedger


def local_execution_ledger_path(
    *,
    system: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Return a per-user Windows-local database path; refuse hosted runtimes."""
    operating_system = platform.system() if system is None else system
    env = os.environ if environ is None else environ
    if operating_system != "Windows":
        raise RuntimeError("Persistent live-execution storage is restricted to the local Windows app.")
    local_app_data = str(env.get("LOCALAPPDATA", "")).strip()
    if not local_app_data:
        raise RuntimeError("Windows LOCALAPPDATA is unavailable; refusing ephemeral storage.")
    root = Path(local_app_data).expanduser()
    if not root.is_absolute():
        raise RuntimeError("LOCALAPPDATA must be an absolute local path.")
    return root / "IndiaTradingDesk" / "execution.sqlite3"


def open_local_execution_ledger(
    *,
    system: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> ExecutionLedger:
    """Open the durable SQLite ledger only on the user's Windows machine."""
    return ExecutionLedger(local_execution_ledger_path(system=system, environ=environ))
