from backend.market_data import fetch_ltp, MarketDataError


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload

    def get(self, *args, **kwargs):
        return FakeResponse(self.payload)


def test_ltp_adapter_marks_exchange_time_unverified():
    quote = fetch_ltp("test-key", "12345", session=FakeSession({
        "instrumentToken": "12345",
        "displayName": "NIFTY",
        "exchange": "NSE",
        "ltp": 25000.5,
    }))
    assert quote["ltp"] == 25000.5
    assert quote["exchange_timestamp"] is None
    assert quote["exchange_time_verified"] is False


def test_ltp_adapter_rejects_token_mismatch():
    try:
        fetch_ltp("test-key", "12345", session=FakeSession({
            "instrumentToken": "99999", "ltp": 25000,
        }))
    except MarketDataError as exc:
        assert "different token" in str(exc)
    else:
        raise AssertionError("Token mismatch should fail closed")


def test_ltp_adapter_rejects_missing_exchange_or_token():
    for payload in (
        {"instrumentToken": "12345", "ltp": 25000},
        {"exchange": "NSE", "ltp": 25000},
    ):
        try:
            fetch_ltp("test-key", "12345", session=FakeSession(payload))
        except MarketDataError:
            pass
        else:
            raise AssertionError("Missing quote identity fields must fail closed")


def test_ltp_adapter_rejects_invalid_price():
    try:
        fetch_ltp("test-key", "12345", session=FakeSession({
            "instrumentToken": "12345", "exchange": "NFO", "ltp": -1,
        }))
    except MarketDataError as exc:
        assert "non-positive" in str(exc)
    else:
        raise AssertionError("Non-positive LTP should fail closed")
