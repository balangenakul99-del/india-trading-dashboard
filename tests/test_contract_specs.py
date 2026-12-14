import pandas as pd
import pytest

from backend.contract_specs import (
    ContractSpecError, INDEX_OPTION_TICK_SIZE_PAISE,
    fetch_nse_lot_sizes, lookup_index_option_spec,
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


class _Response:
    status_code = 200
    content = b"UNDERLYING,SYMBOL,DEC-26\\nNIFTY 50,NIFTY,65\\nNIFTY BANK,BANKNIFTY,30\\n"

    def raise_for_status(self):
        return None


class _Session:
    def __init__(self):
        self.called = None

    def get(self, url, headers, timeout):
        self.called = (url, headers, timeout)
        return _Response()


def test_fetch_uses_official_nse_csv_and_validates_columns():
    session = _Session()
    frame = fetch_nse_lot_sizes(session=session)
    assert list(frame["SYMBOL"]) == ["NIFTY", "BANKNIFTY"]
    assert "User-Agent" in session.called[1]
    spec = lookup_index_option_spec(frame, "NIFTY", "15DEC2026")
    assert spec["lot_size"] == 65
