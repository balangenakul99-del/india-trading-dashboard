from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from backend.unattended import evaluate_unattended_entry_readiness, validate_auto_paper_config

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=IST)


def ready_args():
    return dict(
        capital=1500, paper_only=True, exchange_timestamp_verified=True,
        quote_timestamp=NOW-timedelta(seconds=5),
        signal_timestamp=NOW-timedelta(seconds=60),
        positions_verified=True, open_positions=0,
        orders_verified=True, pending_orders=0,
        session_verified=True, holiday_calendar_verified=True,
        durable_storage_verified=True, single_worker_lock_acquired=True, now=NOW,
    )


def test_config_enforces_1500_cap_and_90_percent_deployment():
    result = validate_auto_paper_config(
        capital=1500, lot_size=65, risk_pct=0.5, daily_loss_pct=2, costs_bps=5
    )
    assert result["max_deployment"] == 1350
    for cap in (0, 1500.01, 100000):
        try:
            validate_auto_paper_config(
                capital=cap, lot_size=65, risk_pct=0.5, daily_loss_pct=2, costs_bps=5
            )
        except ValueError:
            pass
        else:
            raise AssertionError("Unsafe capital must be rejected")


def test_all_unattended_readiness_gates_must_pass():
    assert evaluate_unattended_entry_readiness(**ready_args())["ready"]
    gates = (
        ("exchange_timestamp_verified", False),
        ("positions_verified", False),
        ("orders_verified", False),
        ("session_verified", False),
        ("holiday_calendar_verified", False),
        ("durable_storage_verified", False),
        ("single_worker_lock_acquired", False),
    )
    for key, value in gates:
        args = ready_args()
        args[key] = value
        assert not evaluate_unattended_entry_readiness(**args)["ready"]


def test_stale_quotes_and_signal_bars_block_unattended_entries():
    args = ready_args()
    args["quote_timestamp"] = NOW-timedelta(seconds=31)
    assert not evaluate_unattended_entry_readiness(**args)["ready"]
    args = ready_args()
    args["signal_timestamp"] = NOW-timedelta(seconds=361)
    assert not evaluate_unattended_entry_readiness(**args)["ready"]


def test_unknown_or_open_positions_and_pending_orders_block_entries():
    for key, value in (("open_positions", None), ("open_positions", 1),
                       ("pending_orders", None), ("pending_orders", 1)):
        args = ready_args()
        args[key] = value
        assert not evaluate_unattended_entry_readiness(**args)["ready"]


def test_kill_switch_and_non_paper_mode_block_entries():
    args = ready_args()
    args["kill_switch_active"] = True
    assert not evaluate_unattended_entry_readiness(**args)["ready"]
    args = ready_args()
    args["paper_only"] = False
    assert not evaluate_unattended_entry_readiness(**args)["ready"]
