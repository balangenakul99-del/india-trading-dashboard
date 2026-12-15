import pytest

from backend.live_trading import assert_live_trading_allowed, live_trading_status


def test_live_order_routing_is_locked_by_default():
    status = live_trading_status()
    assert status["enabled"] is False
    assert status["blockers"]
    with pytest.raises(RuntimeError, match="Live trading is locked"):
        assert_live_trading_allowed()
