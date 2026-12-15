import json

import pytest

import backend.angel_credentials as credentials


class FakeKeyring:
    def __init__(self):
        self.values = {}

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def get_password(self, service, username):
        return self.values.get((service, username))

    def delete_password(self, service, username):
        self.values.pop((service, username), None)


def test_credentials_round_trip_uses_default_account(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(credentials, "_keyring_module", lambda: fake)
    values = {"api_key": "api", "client_code": "client", "mpin": "1234", "totp_secret": "BASE32"}
    credentials.save_credentials(values)
    assert credentials.load_saved_credentials() == values
    stored = fake.get_password(credentials.SERVICE_NAME, "client")
    assert json.loads(stored)["mpin"] == "1234"


def test_delete_removes_saved_credentials_and_default(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(credentials, "_keyring_module", lambda: fake)
    values = {"api_key": "api", "client_code": "client", "mpin": "1234", "totp_secret": "BASE32"}
    credentials.save_credentials(values)
    credentials.delete_saved_credentials("client")
    assert credentials.load_saved_credentials() is None


def test_incomplete_credentials_are_rejected(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(credentials, "_keyring_module", lambda: fake)
    with pytest.raises(ValueError):
        credentials.save_credentials({"api_key": "api"})
