"""Connecting Mealie by signing in: CookDex keeps a key it made, never the password (#190)."""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from threading import Barrier, BrokenBarrierError

import pytest
from fastapi.testclient import TestClient

from cookdex.webui_server.routers import settings_api
from cookdex.webui_server.security import hash_password
from tests.mealie_server import SIGN_IN, MealieServer
from tests.webapp import BASE, CSRF, OWNER, login_as, make_app

PASSWORD = SIGN_IN["password"]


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


@pytest.mark.parametrize("had_key", [True, False])
def test_a_key_saved_without_its_address_is_taken_back(signed_in, monkeypatch: pytest.MonkeyPatch, had_key: bool) -> None:
    """Otherwise the next job would send the new Mealie's key to the old address."""
    client, services, mealie = signed_in
    if had_key:
        env = {"MEALIE_URL": "http://127.0.0.1:9/api", "MEALIE_API_KEY": "old-key"}
        assert client.put(f"{BASE}/settings", json={"env": env}, headers=CSRF).status_code == 200
    else:
        services.state.delete_secret("MEALIE_API_KEY")

    def full_disk(*_args) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(services.state, "set_settings", full_disk)
    with pytest.raises(OSError):
        _connect(client, mealie)
    assert mealie.api_keys == {} and _saved_key(services) == ("old-key" if had_key else None)


def test_signing_in_again_leaves_a_key_that_took_over_an_old_id(signed_in) -> None:
    """Mealie on SQLite gives a deleted key's id to the next one."""
    client, services, mealie = signed_in
    _connect(client, mealie)
    del mealie.api_keys[1]
    mealie.handle("POST", "/api/users/api-tokens", {"name": "CookDex"})  # made by hand, with the same name
    _connect(client, mealie)
    assert sorted(mealie.api_keys) == [1, 2] and _saved_key(services) == "made-key-2"


def test_a_running_job_keeps_its_key_until_the_next_sign_in(signed_in, monkeypatch: pytest.MonkeyPatch) -> None:
    client, services, mealie = signed_in
    _connect(client, mealie)
    with monkeypatch.context() as during_a_run:
        during_a_run.setattr(services.runner, "_running", {"run-1": object()})
        _connect(client, mealie)
        assert sorted(mealie.api_keys) == [1, 2]
    _connect(client, mealie)
    assert sorted(mealie.api_keys) == [3] and _saved_key(services) == "made-key-3"


def test_overlapping_sign_ins_never_delete_the_saved_key(signed_in, monkeypatch: pytest.MonkeyPatch) -> None:
    client, services, mealie = signed_in
    both_saved = Barrier(2)
    save = settings_api.put_settings

    def slow_save(*args):
        result = save(*args)
        with suppress(BrokenBarrierError):  # unlocked, both sign-ins get here together
            both_saved.wait(timeout=0.3)
        return result

    monkeypatch.setattr(settings_api, "put_settings", slow_save)
    with ThreadPoolExecutor(2) as pool:
        assert all(r["ok"] for r in pool.map(lambda _n: _connect(client, mealie), range(2)))
    assert [f"made-key-{number}" for number in mealie.api_keys] == [_saved_key(services)]


def test_a_rejected_request_does_not_repeat_the_password(signed_in) -> None:
    client, _services, _mealie = signed_in
    for body in ({"username": "qa", "password": PASSWORD}, {"mealie_url": "x", "username": "qa", "password": PASSWORD * 100}):
        response = client.post(f"{BASE}/settings/connect/mealie", headers=CSRF, json=body)
        assert response.status_code == 422 and response.json()["detail"][0]["msg"]
        assert PASSWORD not in response.text


@pytest.mark.parametrize(("path", "asked"), [("/api/app/about", 0), ("/api/auth/token", 1)])
def test_a_redirect_never_gets_the_password(signed_in, path: str, asked: int) -> None:
    client, _services, mealie = signed_in
    with MealieServer() as elsewhere:
        mealie.redirects[path] = f"{elsewhere.origin}{path}"
        assert not _connect(client, mealie)["ok"]
        assert elsewhere.requests == [] and mealie.requests.count(("POST", "/api/auth/token")) == asked


def test_a_new_key_that_does_not_work_is_removed(signed_in, monkeypatch: pytest.MonkeyPatch) -> None:
    client, services, mealie = signed_in
    before = _saved_key(services)
    monkeypatch.setattr(mealie, "_knows", lambda bearer: bearer == "session-token")
    assert not _connect(client, mealie)["ok"]
    assert mealie.api_keys == {} and _saved_key(services) == before


def test_moving_to_another_mealie_leaves_the_first_ones_keys(signed_in) -> None:
    client, services, mealie = signed_in
    _connect(client, mealie)
    with MealieServer() as second:
        second.handle("POST", "/api/users/api-tokens", {"name": "CookDex"})
        _connect(client, second)
        assert sorted(second.api_keys) == [1, 2] and _saved_key(services) == "made-key-2"
    assert mealie.api_keys == {1: "CookDex"}


def test_a_weak_master_key_is_refused_before_mealie_is_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = make_app(tmp_path, monkeypatch, MO_WEBUI_MASTER_KEY="changeme")[0]
    with MealieServer() as mealie, TestClient(app) as client:
        login_as(client, *OWNER)
        assert _connect(client, mealie)["detail"].startswith("Cannot store secrets")
        assert mealie.requests == []


def test_an_editor_cannot_connect(signed_in) -> None:
    client, services, mealie = signed_in
    services.state.upsert_user("editor", hash_password("Editor-pass1"), role="editor")
    login_as(client, "editor", "Editor-pass1")
    response = client.post(f"{BASE}/settings/connect/mealie", headers=CSRF,
                           json={"mealie_url": mealie.origin, "username": "qa", "password": PASSWORD})
    assert response.status_code == 403 and mealie.requests == []


def test_only_someone_signed_in_can_connect(signed_in) -> None:
    client, _services, mealie = signed_in
    client.cookies.clear()
    response = client.post(f"{BASE}/settings/connect/mealie", headers=CSRF,
                           json={"mealie_url": mealie.origin, "username": "qa", "password": PASSWORD})
    assert response.status_code == 401
