from backend import live_trading


def test_live_routing_is_disabled_and_blockers_are_reported():
    status = live_trading.live_trading_status()
    assert status["enabled"] is False
    assert status["routing_configured"] is False
    assert status["blockers"]


def test_configured_routing_still_requires_every_release_gate(monkeypatch):
    monkeypatch.setattr(live_trading, "LIVE_ORDER_ROUTING_ENABLED", True)
    status = live_trading.live_trading_status()
    assert status["routing_configured"] is True
    assert status["enabled"] is False
    assert status["blockers"]
