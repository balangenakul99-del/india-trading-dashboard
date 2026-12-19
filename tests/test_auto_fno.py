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



def test_dashboard_reconciles_legacy_futures_positions_and_daily_pnl(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    auto_fno.save_config(1500, 65, 0, 0.5, 2, 5, False)
    today = auto_fno._now()
    with auto_fno._db() as con:
        con.execute(
            """INSERT INTO trades
            (symbol,side,lots,lot_size,entry,stop,target,exit,gross_pnl,costs,net_pnl,
             status,entry_time,exit_time,entry_bar,exit_reason,created_at)
            VALUES ('NIFTY','LONG',1,65,100,95,110,105,325,5,320,
                    'CLOSED',?,?,?,'Target',?)""",
            (today, today, today, today),
        )
        con.execute(
            """INSERT INTO trades
            (symbol,side,lots,lot_size,entry,stop,target,status,entry_time,entry_bar,created_at)
            VALUES ('BANKNIFTY','SHORT',1,15,50000,50100,49800,
                    'OPEN',?,?,?)""",
            (today, today, today),
        )
    dashboard = auto_fno.get_auto_paper_dashboard()
    assert dashboard["balance"] == 1820
    assert dashboard["realised_pnl"] == 320
    assert dashboard["daily_pnl"] == 320
    assert dashboard["open_positions"] == 1
    assert dashboard["open_trade_kind"] == "future"



@pytest.mark.parametrize("bad_ltp", [float("nan"), float("inf"), 0.0, -1.0])
def test_option_quote_rejects_non_finite_or_non_positive_prices(bad_ltp):
    with pytest.raises(ValueError, match="finite positive"):
        auto_fno._option_quote(
            "123",
            lambda tokens, api, client, jwt: [{"ltp": bad_ltp}],
            "api", "client", "jwt",
        )



def test_open_paper_position_stop_is_managed_without_underlying_candles(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pandas as pd

    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    auto_fno.save_config(1500, 65, 0, 0.5, 2, 5, True)
    entry_time = "2026-12-15T10:00:00+05:30"
    with auto_fno._db() as con:
        con.execute(
            """INSERT INTO option_trades
            (underlying,option_symbol,token,expiry,strike,option_type,lots,lot_size,
             entry,stop,target,status,entry_time,entry_bar)
            VALUES ('NIFTY','NIFTY26DEC25000CE','123','31DEC2026',25000,'CE',1,65,
                    100,70,150,'OPEN',?,?)""",
            (entry_time, entry_time),
        )
    monkeypatch.setattr(auto_fno, "_option_quote", lambda *args: (60.0, entry_time))
    now = datetime(2026, 12, 15, 11, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    status = auto_fno.process_option_bar(
        "NIFTY", pd.DataFrame(), None, lambda *args: [],
        "api", "client", "jwt", now=now,
    )
    trades = auto_fno.get_option_trades()
    assert status.startswith("Closed simulated")
    assert trades.iloc[0]["status"] == "CLOSED"
    assert trades.iloc[0]["exit_reason"] == "Premium stop"



def test_cycle_requires_connected_stream_even_with_verified_exchange_bars(monkeypatch):
    captured = {}

    def fake_process(*args, **kwargs):
        captured.update(kwargs)
        return "Entry blocked: WebSocket disconnected."

    monkeypatch.setattr(auto_fno, "_verified_exchange_candles", lambda *args, **kwargs: True)
    monkeypatch.setattr(auto_fno, "process_option_bar", fake_process)
    import backend.nse_session as nse_session
    monkeypatch.setattr(nse_session, "is_verified_fno_session", lambda value: True)

    result = auto_fno.run_auto_paper_cycle(
        "NIFTY", "98765", object(),
        lambda *args: (_ for _ in ()).throw(AssertionError("Yahoo fallback should not be used")),
        lambda *args: [],
        "api", "client", "jwt",
        stream_connected=False,
        exchange_candles=object(),
    )
    assert result.startswith("Market WebSocket disconnected")
    assert captured["underlying_timestamp_verified"] is False
    assert captured["trading_session_verified"] is True
    assert captured["candles_are_completed"] is True



def test_new_option_entries_pause_before_market_close(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pandas as pd

    monkeypatch.setattr(auto_fno, "DB_PATH", tmp_path / "paper.sqlite3")
    auto_fno.save_config(1500, 65, 0, 0.5, 2, 5, True)
    now = datetime(2026, 12, 21, 15, 16, tzinfo=ZoneInfo("Asia/Kolkata"))
    status = auto_fno.process_option_bar(
        "NIFTY", pd.DataFrame(), None, lambda *args: [],
        "api", "client", "jwt", now=now,
        underlying_timestamp_verified=True,
        trading_session_verified=True,
    )
    assert "paused 15 minutes" in status
