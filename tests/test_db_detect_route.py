"""Detect keeps the database password on the server (UAT 2026-11-29, #241 follow-ups)."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cookdex.webui_server.routers import settings_api
from tests.webapp import BASE, OWNER, make_app
from tests.webapp import CSRF as _CSRF
from tests.webapp import login_as as login

PASSWORD = "s3cret-Detect-77"


@contextmanager
def _owner(app) -> Iterator[TestClient]:
    with TestClient(app) as client:
        login(client, *OWNER)
        yield client


def test_detect_saves_the_url_and_sends_back_no_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = {"MEALIE_PG_HOST": "localhost", "MEALIE_PG_PORT": "5432", "MEALIE_PG_DB": "mealie",
             "MEALIE_PG_USER": "mealie", "MEALIE_PG_PASS": PASSWORD}
    seen: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        settings_api, "_detect_db_credentials",
        lambda host, user, key: (seen.append((host, user, key)) or (True, "Detected postgres credentials.", found)),
    )
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        response = client.post(
            f"{BASE}/settings/detect/db",
            json={"ssh_host": "mealie.lan", "ssh_user": "cookdex-tunnel", "ssh_key": "cookdex_mealie"},
            headers=_CSRF,
        )
        assert response.status_code == 200, response.text
        assert PASSWORD not in response.text and f"mealie:{PASSWORD}" not in response.text
        body = response.json()
        assert body["ok"] is True and body["saved"] is True
        assert body["detected"] == {"host": "localhost", "port": 5432, "database": "mealie", "user": "mealie",
                                    "password_found": True}
        settings = client.get(f"{BASE}/settings")
        assert PASSWORD not in settings.text
        assert settings.json()["env"]["MEALIE_DB_URL"]["has_value"] is True

    services = app.state.services
    stored = services.cipher.decrypt(services.state.list_encrypted_secrets()["MEALIE_DB_URL"])
    assert stored == f"postgresql://mealie:{PASSWORD}@localhost:5432/mealie"
    plain = services.state.list_settings()
    assert (plain["MEALIE_DB_SSH_HOST"], plain["MEALIE_DB_SSH_USER"], plain["MEALIE_DB_SSH_KEY"]) == (
        "mealie.lan", "cookdex-tunnel", "cookdex_mealie",
    )
    assert PASSWORD not in str(plain)
    assert seen == [("mealie.lan", "cookdex-tunnel", "cookdex_mealie")]


def test_a_failed_detect_saves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_api, "_detect_db_credentials", lambda *_a: (False, "No Mealie Docker container found.", {}))
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        before = app.state.services.state.list_settings()
        body = client.post(f"{BASE}/settings/detect/db", json={"ssh_host": "mealie.lan"}, headers=_CSRF).json()
    assert body["ok"] is False and body["detected"] == {}
    assert "MEALIE_DB_URL" not in app.state.services.state.list_encrypted_secrets()
    assert app.state.services.state.list_settings() == before


def test_detect_says_when_it_replaced_a_saved_connection_string(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = {"MEALIE_PG_HOST": "localhost", "MEALIE_PG_USER": "mealie", "MEALIE_PG_PASS": PASSWORD, "MEALIE_PG_DB": "mealie"}
    monkeypatch.setattr(settings_api, "_detect_db_credentials", lambda *_a: (True, "Detected postgres credentials.", found))
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        typed = {"MEALIE_DB_URL": "postgresql://other:typed-pw@db.lan:5432/mealie", "MEALIE_DB_SSH_HOST": "mealie.lan"}
        assert client.put(f"{BASE}/settings", json={"env": typed}, headers=_CSRF).status_code == 200
        first = client.post(f"{BASE}/settings/detect/db", json={"ssh_host": "mealie.lan"}, headers=_CSRF).json()
        assert "replacing the connection string saved before" in first["detail"]
        again = client.post(f"{BASE}/settings/detect/db", json={"ssh_host": "mealie.lan"}, headers=_CSRF).json()
        assert "replacing" not in again["detail"]


def test_detect_under_a_weak_master_key_saves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Detect saves a password; with a weak master key it mustn't store one."""
    from cookdex.webui_server.settings import WebUISettings

    found = {"MEALIE_PG_HOST": "localhost", "MEALIE_PG_USER": "mealie", "MEALIE_PG_PASS": PASSWORD}
    called: list[tuple] = []
    monkeypatch.setattr(settings_api, "_detect_db_credentials",
                        lambda *a: called.append(a) or (True, "Detected postgres credentials.", found))
    app = make_app(tmp_path, monkeypatch)[0]
    # A property on the class wins over the frozen instance's field.
    monkeypatch.setattr(WebUISettings, "weak_master_key", property(lambda _self: True), raising=False)
    with _owner(app) as client:
        services = app.state.services
        body = client.post(f"{BASE}/settings/detect/db", json={"ssh_host": "mealie.lan"}, headers=_CSRF).json()
    assert body["ok"] is False and "weak default" in body["detail"]
    assert called == []
    assert "MEALIE_DB_URL" not in services.state.list_encrypted_secrets()
    assert "MEALIE_DB_SSH_HOST" not in services.state.list_settings()
