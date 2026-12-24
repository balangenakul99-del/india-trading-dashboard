from pathlib import Path
import hashlib

import pytest

from backend.local_execution_store import (
    local_execution_ledger_path,
    open_local_execution_ledger,
)


def test_ledger_path_is_under_windows_local_app_data(tmp_path):
    account_key = "CLIENT-001"
    path = local_execution_ledger_path(
        account_key,
        system="Windows",
        environ={"LOCALAPPDATA": str(tmp_path / "Local")},
    )
    scope = hashlib.sha256(account_key.encode()).hexdigest()[:16]
    assert path == tmp_path / "Local" / "IndiaTradingDesk" / "accounts" / scope / "execution.sqlite3"


def test_refuse_cloud_or_non_windows_runtime(tmp_path):
    with pytest.raises(RuntimeError, match="local Windows"):
        local_execution_ledger_path(
            "CLIENT-001",
            system="Linux",
            environ={"LOCALAPPDATA": str(tmp_path)},
        )


def test_refuse_missing_or_relative_local_app_data():
    with pytest.raises(RuntimeError, match="LOCALAPPDATA"):
        local_execution_ledger_path("CLIENT-001", system="Windows", environ={})
    with pytest.raises(RuntimeError, match="absolute"):
        local_execution_ledger_path(
            "CLIENT-001", system="Windows",
            environ={"LOCALAPPDATA": "relative/path"},
        )


def test_open_ledger_creates_database_only_under_local_app_data(tmp_path):
    root = tmp_path / "Local"
    ledger = open_local_execution_ledger(
        "CLIENT-001",
        system="Windows",
        environ={"LOCALAPPDATA": str(root)},
    )
    scope = hashlib.sha256(b"CLIENT-001").hexdigest()[:16]
    assert Path(ledger.path).is_file()
    assert Path(ledger.path).parent == root / "IndiaTradingDesk" / "accounts" / scope
    assert ledger.kill_switch_active() is True


def test_each_broker_account_gets_a_separate_database(tmp_path):
    env = {"LOCALAPPDATA": str(tmp_path / "Local")}
    first = local_execution_ledger_path("CLIENT-001", system="Windows", environ=env)
    second = local_execution_ledger_path("CLIENT-002", system="Windows", environ=env)
    assert first != second


def test_account_scope_is_required(tmp_path):
    with pytest.raises(ValueError, match="account scope"):
        local_execution_ledger_path(
            " ", system="Windows", environ={"LOCALAPPDATA": str(tmp_path)}
        )
