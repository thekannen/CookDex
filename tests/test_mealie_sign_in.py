"""Connecting Mealie by signing in: CookDex keeps a key it made, never the password (#190)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.mealie_server import MealieServer
from tests.webapp import BASE, CSRF, OWNER, login_as, make_app

PASSWORD = "right-password"


@pytest.fixture()
def signed_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """(a signed-in owner's client, the app's services, a fake Mealie)."""
    app = make_app(tmp_path, monkeypatch)[0]
    with MealieServer() as mealie, TestClient(app) as client:
        login_as(client, *OWNER)
        yield client, app.state.services, mealie


def _connect(client: TestClient, mealie: MealieServer, password: str = PASSWORD) -> dict:
    response = client.post(f"{BASE}/settings/connect/mealie", headers=CSRF,
                           json={"mealie_url": mealie.origin, "username": " qa ", "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def _saved_key(services) -> str | None:
    stored = services.state.list_encrypted_secrets().get("MEALIE_API_KEY")
    return services.cipher.decrypt(stored) if stored else None


def test_signing_in_saves_a_new_key_and_never_the_password(signed_in, tmp_path: Path, caplog) -> None:
    client, services, mealie = signed_in
    caplog.set_level(logging.DEBUG)
    result = _connect(client, mealie)
    assert result["ok"] and result["detail"].startswith("Connected to Mealie v3.33.0 as qa.")
    assert _saved_key(services) == "made-key-1" and mealie.api_keys == {1: "CookDex"}
    assert services.state.list_settings()["MEALIE_URL"] == mealie.url
    sent_back = json.dumps(result)
    assert "made-key-1" not in sent_back and "session-token" not in sent_back and PASSWORD not in sent_back
    assert PASSWORD not in caplog.text and "made-key-1" not in caplog.text
    kept = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    for secret in (PASSWORD, "made-key-1", "session-token"):
        assert secret.encode() not in kept


def test_signing_in_again_replaces_the_key_it_made(signed_in) -> None:
    client, services, mealie = signed_in
    _connect(client, mealie)
    _connect(client, mealie)
    assert _saved_key(services) == "made-key-2" and mealie.api_keys == {2: "CookDex"}


@pytest.mark.parametrize(
    ("change", "password", "expected"),
    [
        ({}, "wrong", "Mealie didn't accept that username and password."),
        ({"sign_in_status": 423}, PASSWORD, "Mealie locked this account"),
        ({"about": {"version": "v3.33.0", "allowPasswordLogin": False}}, PASSWORD, "This Mealie doesn't allow signing in with a password."),
        ({"about": {"hello": "world"}}, PASSWORD, "No Mealie API at this address."),
    ],
)
def test_a_refused_sign_in_says_why_and_saves_nothing(signed_in, change: dict, password: str, expected: str) -> None:
    client, services, mealie = signed_in
    for name, value in change.items():
        setattr(mealie, name, value)
    before = services.state.list_settings(), _saved_key(services)
    result = _connect(client, mealie, password)
    assert not result["ok"] and result["detail"].startswith(expected)
    assert (services.state.list_settings(), _saved_key(services)) == before and mealie.api_keys == {}


def test_a_single_sign_on_mealie_never_sees_the_password(signed_in) -> None:
    client, _services, mealie = signed_in
    mealie.about = {"version": "v3.33.0", "allowPasswordLogin": False}
    _connect(client, mealie)
    assert ("POST", "/api/auth/token") not in mealie.requests


def test_a_limited_account_is_told_what_wont_work(signed_in) -> None:
    client, _services, mealie = signed_in
    mealie.user = {"admin": False, "canManage": False, "canOrganize": True}
    result = _connect(client, mealie)
    assert result["ok"] and "can't manage its Mealie group" in result["detail"]


def test_a_key_that_cant_be_saved_is_removed_from_mealie(signed_in, monkeypatch: pytest.MonkeyPatch) -> None:
    client, services, mealie = signed_in

    def full_disk(*_args) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(services.state, "set_secret", full_disk)
    with pytest.raises(OSError):
        _connect(client, mealie)
    assert mealie.api_keys == {}


def test_only_an_owner_can_connect(signed_in) -> None:
    client, _services, mealie = signed_in
    client.cookies.clear()
    response = client.post(f"{BASE}/settings/connect/mealie", headers=CSRF,
                           json={"mealie_url": mealie.origin, "username": "qa", "password": PASSWORD})
    assert response.status_code == 401
