import pytest

import backend.auto_fno as auto_fno


def test_dashboard_starts_with_safe_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    dashboard = auto_fno.get_auto_paper_dashboard()
    assert dashboard["balance"] == 1500.0
    assert dashboard["open_positions"] == 0
    assert dashboard["open_trade"] is None
    assert dashboard["config"]["enabled"] == 0


def test_auto_paper_switch_uses_backend_risk_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    config = auto_fno.set_auto_paper_enabled(True, 65)
    assert config["enabled"] == 1
    assert config["capital"] == 1500.0
    assert config["lot_size"] == 65
    assert config["risk_pct"] == auto_fno.DEFAULT_RISK_PCT
    assert config["daily_loss_pct"] == auto_fno.DEFAULT_DAILY_LOSS_PCT
    assert config["costs_bps"] == auto_fno.DEFAULT_COSTS_BPS


def test_pause_switch_does_not_change_account_capital(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    auto_fno.set_auto_paper_enabled(True, 65)
    config = auto_fno.set_auto_paper_enabled(False, 65)
    assert config["enabled"] == 0
    assert config["capital"] == 1500.0


def test_legacy_capital_over_limit_cannot_be_armed(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    with auto_fno._db() as con:
        con.execute(
            """INSERT INTO config
            (id,capital,lot_size,margin_per_lot,risk_pct,daily_loss_pct,costs_bps,enabled,updated_at)
            VALUES (1,1600,65,0,0.5,2,5,0,'2026-12-15T09:00:00+05:30')"""
        )
    with pytest.raises(ValueError, match="₹1,500"):
        auto_fno.set_auto_paper_enabled(True, 65)



def test_cycle_delegates_strategy_and_keeps_unverified_entry_gates_closed(monkeypatch):
    captured = {}

    def fake_process(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return "Entry blocked: exchange timestamp is not verified."

    monkeypatch.setattr(auto_fno, "process_option_bar", fake_process)
    result = auto_fno.run_auto_paper_cycle(
        "NIFTY", "98765", object(),
        lambda symbol, period, interval: "candles",
        lambda tokens, api, client, jwt: [],
        "api", "client", "jwt", stream_connected=True,
    )
    assert result.startswith("Entry blocked")
    assert captured["args"][0] == "NIFTY"
    assert captured["args"][1] == "candles"
    assert captured["args"][2] is not None
    assert captured["kwargs"]["underlying_timestamp_verified"] is False
    assert captured["kwargs"]["trading_session_verified"] is False
    assert captured["kwargs"]["selected_contract_token"] == "98765"
