from pathlib import Path

import pytest

from backend.local_execution_store import (
    local_execution_ledger_path,
    open_local_execution_ledger,
)


def test_ledger_path_is_under_windows_local_app_data(tmp_path):
    path = local_execution_ledger_path(
        system="Windows",
        environ={"LOCALAPPDATA": str(tmp_path / "Local")},
    )
    assert path == tmp_path / "Local" / "IndiaTradingDesk" / "execution.sqlite3"


def test_refuse_cloud_or_non_windows_runtime(tmp_path):
    with pytest.raises(RuntimeError, match="local Windows"):
        local_execution_ledger_path(
            system="Linux",
            environ={"LOCALAPPDATA": str(tmp_path)},
        )


def test_refuse_missing_or_relative_local_app_data():
    with pytest.raises(RuntimeError, match="LOCALAPPDATA"):
        local_execution_ledger_path(system="Windows", environ={})
    with pytest.raises(RuntimeError, match="absolute"):
        local_execution_ledger_path(
            system="Windows",
            environ={"LOCALAPPDATA": "relative/path"},
        )


def test_open_ledger_creates_database_only_under_local_app_data(tmp_path):
    root = tmp_path / "Local"
    ledger = open_local_execution_ledger(
        system="Windows",
        environ={"LOCALAPPDATA": str(root)},
    )
    assert Path(ledger.path).is_file()
    assert Path(ledger.path).parent == root / "IndiaTradingDesk"
    assert ledger.kill_switch_active() is True
