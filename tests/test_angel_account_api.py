import json
from types import SimpleNamespace

import pytest

from backend.angel_account_api import (
    AccountSnapshotError,
    AngelOneAccountAPI,
    ORDER_BOOK_PATH,
    POSITION_PATH,
    RMS_PATH,
    TRADE_BOOK_PATH,
)


class FakeSession:
    def headers(self):
        return {"Authorization": "Bearer test"}


class FakeTransport:
    def __init__(self, response):
        self.response = response
        self.paths = []

    def get_account_data(self, path, headers):
        self.paths.append((path, headers))
        return self.response


def response(body, status=200):
    return SimpleNamespace(status=status, data=json.dumps(body).encode())


def test_reads_order_trade_and_rms_snapshots():
    order_transport = FakeTransport(response({"status": True, "data": [{"orderid": "1"}]}))
    api = AngelOneAccountAPI(session=FakeSession(), transport=order_transport)
    assert api.get_order_book() == [{"orderid": "1"}]
    assert order_transport.paths[0][0] == ORDER_BOOK_PATH

    trade_transport = FakeTransport(response({"status": True, "data": [{"orderid": "1"}]}))
    assert AngelOneAccountAPI(
        session=FakeSession(), transport=trade_transport
    ).get_trade_book() == [{"orderid": "1"}]
    assert trade_transport.paths[0][0] == TRADE_BOOK_PATH

    rms_transport = FakeTransport(response({"status": True, "data": {"availablecash": "1500"}}))
    assert AngelOneAccountAPI(
        session=FakeSession(), transport=rms_transport
    ).get_rms()["availablecash"] == "1500"
    assert rms_transport.paths[0][0] == RMS_PATH


@pytest.mark.parametrize("body", [
    {"status": False, "message": "session expired"},
    [],
])
def test_rejects_untrusted_or_malformed_snapshots(body):
    api = AngelOneAccountAPI(
        session=FakeSession(), transport=FakeTransport(response(body))
    )
    with pytest.raises(AccountSnapshotError):
        api.get_order_book()


@pytest.mark.parametrize("path", [ORDER_BOOK_PATH, TRADE_BOOK_PATH, POSITION_PATH])
def test_null_list_data_fails_closed_instead_of_claiming_no_rows(path):
    api = AngelOneAccountAPI(
        session=FakeSession(),
        transport=FakeTransport(response({"status": True, "data": None})),
    )
    with pytest.raises(AccountSnapshotError, match="unexpected account-list shape"):
        if path == ORDER_BOOK_PATH:
            api.get_order_book()
        elif path == TRADE_BOOK_PATH:
            api.get_trade_book()
        else:
            api.get_positions()


def test_http_error_does_not_become_empty_snapshot():
    api = AngelOneAccountAPI(
        session=FakeSession(),
        transport=FakeTransport(response({"status": True, "data": []}, status=403)),
    )
    with pytest.raises(AccountSnapshotError, match="HTTP 403"):
        api.get_order_book()
