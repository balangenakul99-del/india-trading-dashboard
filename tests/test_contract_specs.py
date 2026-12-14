import pandas as pd
import pytest

from backend.contract_specs import (
    ContractSpecError, INDEX_OPTION_TICK_SIZE_PAISE,
    lookup_index_option_spec,
)


def _lot_frame():
    return pd.DataFrame([
        {"UNDERLYING": "NIFTY 50", "SYMBOL": "NIFTY", "DEC-26": "65", "JAN-27": "65"},
        {"UNDERLYING": "NIFTY BANK", "SYMBOL": "BANKNIFTY", "DEC-26": "30", "JAN-27": "30"},
    ])


def test_nifty_lot_size_is_resolved_from_expiry_month():
    spec = lookup_index_option_spec(_lot_frame(), "NIFTY", "15DEC2026")
    assert spec["lot_size"] == 65
    assert spec["expiry_month"] == "DEC-26"
    assert spec["tick_size_paise"] == INDEX_OPTION_TICK_SIZE_PAISE


def test_banknifty_lot_size_is_resolved_from_official_table():
    spec = lookup_index_option_spec(_lot_frame(), "BANKNIFTY", pd.Timestamp("2026-12-15").date())
    assert spec["lot_size"] == 30


def test_missing_expiry_lot_is_rejected_not_guessed():
    frame = _lot_frame()
    frame.loc[frame["SYMBOL"] == "NIFTY", "DEC-26"] = ""
    with pytest.raises(ContractSpecError, match="no valid permitted lot size"):
        lookup_index_option_spec(frame, "NIFTY", "15DEC2026")


def test_unsupported_underlying_is_rejected():
    with pytest.raises(ContractSpecError, match="Unsupported"):
        lookup_index_option_spec(_lot_frame(), "FINNIFTY", "15DEC2026")
