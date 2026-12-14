from datetime import datetime
from zoneinfo import ZoneInfo

from backend.risk import validate_paper_entry
from backend.decision import assess_option_candidate

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=IST)


def test_budget_cap_and_verified_contract_are_required():
    result = validate_paper_entry(
        capital=1500, deployment_fraction=0.90, premium=10,
        lot_size=65, lots=1, open_positions=0,
        quote_fetched_at=NOW, exchange_timestamp_verified=True, now=NOW,
    )
    assert result["allowed"]
    assert result["max_premium"] == 1350


def test_unverified_exchange_timestamp_blocks_entry():
    result = validate_paper_entry(
        premium=10, lot_size=65, lots=1, open_positions=0,
        quote_fetched_at=NOW, exchange_timestamp_verified=False, now=NOW,
    )
    assert not result["allowed"]
    assert any("Exchange timestamp" in reason for reason in result["reasons"])


def test_budget_excess_blocks_entry():
    result = validate_paper_entry(
        premium=21, lot_size=65, lots=1, open_positions=0,
        quote_fetched_at=NOW, exchange_timestamp_verified=True, now=NOW,
    )
    assert not result["allowed"]


def test_missing_lot_size_blocks_entry():
    result = validate_paper_entry(
        premium=10, lot_size=None, lots=1, open_positions=0,
        quote_fetched_at=NOW, exchange_timestamp_verified=True, now=NOW,
    )
    assert not result["allowed"]


def test_only_aligned_ce_with_positive_scenario_can_pass():
    result = assess_option_candidate(
        technical={"available": True, "bias": "CE bias"},
        option_type="CE", expected_return=0.08, profitable_probability=0.60,
        premium=10, lot_size=65, capital=1500, deployment_fraction=0.90,
        open_positions=0,
    )
    assert result["decision"] == "BUY_CE"


def test_conflicting_technical_bias_is_no_trade():
    result = assess_option_candidate(
        technical={"available": True, "bias": "PE bias"},
        option_type="CE", expected_return=0.08, profitable_probability=0.60,
        premium=10, lot_size=65, capital=1500, deployment_fraction=0.90,
        open_positions=0,
    )
    assert result["decision"] == "NO_TRADE"


def test_unknown_open_position_state_blocks_entry():
    result = validate_paper_entry(
        premium=10, lot_size=65, lots=1,
        quote_fetched_at=NOW, exchange_timestamp_verified=True, now=NOW,
    )
    assert not result["allowed"]
    assert any("Open-position count" in reason for reason in result["reasons"])


def test_fractional_open_position_count_is_invalid():
    result = validate_paper_entry(
        premium=10, lot_size=65, lots=1, open_positions=0.5,
        quote_fetched_at=NOW, exchange_timestamp_verified=True, now=NOW,
    )
    assert not result["allowed"]
    assert any("Open-position count" in reason for reason in result["reasons"])


def test_decision_gate_requires_known_open_position_count():
    result = assess_option_candidate(
        technical={"available": True, "bias": "CE bias"},
        option_type="CE", expected_return=0.08, profitable_probability=0.60,
        premium=10, lot_size=65, capital=1500, deployment_fraction=0.90,
    )
    assert result["decision"] == "NO_TRADE"
    assert any("Open-position count" in reason for reason in result["reasons"])
