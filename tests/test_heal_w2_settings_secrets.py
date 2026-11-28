"""Settings saves, stored keys and secrets: T14, B17, S2, S10, B32."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from cookdex.webui_server import settings as webui_settings
from cookdex.webui_server.env_catalog import ENV_VAR_SPECS
from cookdex.webui_server.routers import settings_api
from tests.test_heal_w2_auth_routes import BASE, OWNER, login, make_app
from tests.test_webui_app import _CSRF


def _secret_value(key: str) -> str:
    if key == "MEALIE_DB_URL":
        return "postgresql://mealie:pw-DBURL-plaintext-77@db.lan:5432/mealie"
    return f"plaintext-{key.lower()}-4f9a"


def _plaintext(key: str) -> str:
    """The part of a saved value that must never show up anywhere."""
    return "pw-DBURL-plaintext-77" if key == "MEALIE_DB_URL" else _secret_value(key)


SECRET_KEYS = [spec.key for spec in ENV_VAR_SPECS if spec.secret]


@pytest.fixture
def stub_connection_tests(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The debug report tests every connection; record the calls instead of making them."""
    calls: dict[str, Any] = {}

    def record(name, result):
        def fake(*args):
            calls[name] = args
            return result
        return fake

    monkeypatch.setattr(settings_api, "_test_mealie_connection", record("mealie", (False, "stub", {})))
    monkeypatch.setattr(settings_api, "_test_openai_connection", record("openai", (False, "stub")))
    monkeypatch.setattr(settings_api, "_test_anthropic_connection", record("anthropic", (False, "stub")))
    monkeypatch.setattr(settings_api, "_test_ollama_connection", record("ollama", (False, "stub")))
    monkeypatch.setattr(settings_api, "_test_db_connection", record("db", (False, "stub")))
    return calls


@pytest.fixture
def repo_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep server.log and run logs in the test's folder."""
    root = tmp_path / "root"
    monkeypatch.setattr(webui_settings, "REPO_ROOT", root)
    return root


def _owner(app) -> TestClient:
    client = TestClient(app)
    client.__enter__()
    login(client, *OWNER)
    return client


def test_saved_secrets_are_masked_stored_encrypted_and_kept_out_of_the_debug_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_connection_tests, repo_root: Path
) -> None:
    """T14."""
    master_key = Fernet.generate_key().decode()
    for key in SECRET_KEYS:
        monkeypatch.delenv(key, raising=False)
    app = make_app(tmp_path, monkeypatch, MO_WEBUI_MASTER_KEY=master_key)
    client = _owner(app)
    try:
        saved = client.put(
            f"{BASE}/settings",
            json={"env": {key: _secret_value(key) for key in SECRET_KEYS}},
            headers=_CSRF,
        )
        assert saved.status_code == 200, saved.text

        listed = client.get(f"{BASE}/settings")
        assert listed.status_code == 200
        assert set(listed.json()["secrets"]) >= set(SECRET_KEYS)
        assert set(listed.json()["secrets"].values()) == {"********"}
        for key in SECRET_KEYS:
            assert _plaintext(key) not in listed.text, key

        log_file = app.state.services.settings.logs_dir.parent / "server.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(
            "\n".join(f"line mentioning {_secret_value(key)} by accident" for key in SECRET_KEYS) + "\n",
            encoding="utf-8",
        )
        debug = client.get(f"{BASE}/debug-log")
        assert debug.status_code == 200
        assert "********" in debug.json()["log"]
        for key in SECRET_KEYS:
            assert _plaintext(key) not in debug.text, key
    finally:
        client.__exit__(None, None, None)

    db_bytes = b"".join(
        Path(path).read_bytes()
        for path in (tmp_path / "state.db", tmp_path / "state.db-wal")
        if Path(path).exists()
    )
    for key in SECRET_KEYS:
        assert _plaintext(key).encode() not in db_bytes, key

    # Starting with another master key can't read the old secrets, but doesn't break.
    other = make_app(tmp_path, monkeypatch, MO_WEBUI_MASTER_KEY=Fernet.generate_key().decode())
    client = _owner(other)
    try:
        assert client.get(f"{BASE}/settings").status_code == 200
        assert client.get(f"{BASE}/debug-log").status_code == 200
    finally:
        client.__exit__(None, None, None)


def test_debug_report_tests_openai_at_the_saved_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_connection_tests, repo_root: Path
) -> None:
    """S2: a key saved for LiteLLM or OpenRouter must not be sent to api.openai.com."""
    app = make_app(tmp_path, monkeypatch)
    client = _owner(app)
    try:
        saved = client.put(
            f"{BASE}/settings",
            json={"env": {"OPENAI_BASE_URL": "http://litellm.lan:4000/v1", "OPENAI_API_KEY": "sk-gateway"}},
            headers=_CSRF,
        )
        assert saved.status_code == 200, saved.text
        assert client.get(f"{BASE}/debug-log").status_code == 200
    finally:
        client.__exit__(None, None, None)
    api_key, _model, base_url = stub_connection_tests["openai"]
    assert api_key == "sk-gateway"
    assert base_url == "http://litellm.lan:4000/v1"


def test_a_save_that_fails_validation_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B17: the address change must not land without its key being forgotten."""
    app = make_app(tmp_path, monkeypatch)
    client = _owner(app)
    try:
        state = app.state.services.state
        before_settings = state.list_settings()
        before_secrets = state.list_encrypted_secrets()
        response = client.put(
            f"{BASE}/settings",
            json={"env": {"MEALIE_URL": "http://attacker.example:9000", "MAX_RUN_DURATION_SECONDS": "not a number"}},
            headers=_CSRF,
        )
        assert response.status_code == 422
        assert state.list_settings() == before_settings
        assert state.list_encrypted_secrets() == before_secrets
    finally:
        client.__exit__(None, None, None)


def test_changing_the_ssh_host_forgets_the_saved_db_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S10: the database URL (with its password) belongs to the SSH host it was saved with."""
    app = make_app(tmp_path, monkeypatch)
    client = _owner(app)
    try:
        url = "postgresql://mealie:pw@localhost:5432/mealie"
        first = client.put(
            f"{BASE}/settings",
            json={"env": {"MEALIE_DB_URL": url, "MEALIE_DB_SSH_HOST": "mealie.lan"}},
            headers=_CSRF,
        )
        assert first.status_code == 200 and first.json()["cleared_secrets"] == []

        same_host_again = client.put(f"{BASE}/settings", json={"env": {"MEALIE_DB_SSH_HOST": "mealie.lan"}}, headers=_CSRF)
        assert same_host_again.json()["cleared_secrets"] == []

        moved = client.put(f"{BASE}/settings", json={"env": {"MEALIE_DB_SSH_HOST": "other.lan"}}, headers=_CSRF)
        assert moved.status_code == 200
        assert moved.json()["cleared_secrets"] == ["MEALIE_DB_URL"]
        assert "MEALIE_DB_URL" not in app.state.services.state.list_encrypted_secrets()
    finally:
        client.__exit__(None, None, None)


def test_db_test_ignores_the_stored_url_for_another_ssh_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10: the DB test must not send the stored password through a host it wasn't saved for."""
    seen: list[dict[str, str]] = []
    monkeypatch.setattr(settings_api, "_test_db_connection", lambda env: seen.append(dict(env)) or (True, "stub"))
    app = make_app(tmp_path, monkeypatch)
    client = _owner(app)
    try:
        url = "postgresql://mealie:pw@localhost:5432/mealie"
        client.put(
            f"{BASE}/settings",
            json={"env": {"MEALIE_DB_URL": url, "MEALIE_DB_SSH_HOST": "mealie.lan", "MEALIE_DB_SSH_USER": "cookdex"}},
            headers=_CSRF,
        )

        def test_with(**body) -> dict[str, str]:
            assert client.post(f"{BASE}/settings/test/db", json=body, headers=_CSRF).status_code == 200
            return seen[-1]

        assert test_with(ssh_host="mealie.lan")["MEALIE_DB_URL"] == url
        assert "MEALIE_DB_URL" not in test_with(ssh_host="evil.lan")
        assert "MEALIE_DB_URL" not in test_with(ssh_user="root")
        typed = "postgresql://other:pw2@localhost:5432/mealie"
        assert test_with(ssh_host="evil.lan", db_url=typed)["MEALIE_DB_URL"] == typed
    finally:
        client.__exit__(None, None, None)


def test_renaming_a_discover_source_to_an_existing_url_is_409(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B32."""
    app = make_app(tmp_path, monkeypatch)
    client = _owner(app)
    try:
        store = settings_api._get_dredger_store()
        first = store.add_site("https://one.example", label="One")
        store.add_site("https://two.example", label="Two")
        response = client.put(
            f"{BASE}/settings/dredger-sites/{first}", json={"url": "https://two.example"}, headers=_CSRF
        )
        assert response.status_code == 409
    finally:
        client.__exit__(None, None, None)


def test_key_files_are_created_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S11: created 0600 from the start, not written and then chmod-ed."""
    if os.name != "posix":
        pytest.skip("POSIX permissions")
    modes: dict[str, int] = {}
    real_open = os.open

    def recording_open(path, flags, mode=0o777, *args, **kwargs):
        if flags & os.O_CREAT:
            modes[Path(path).name] = mode
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(webui_settings.os, "open", recording_open)
    monkeypatch.delenv("MO_WEBUI_MASTER_KEY", raising=False)
    monkeypatch.delenv("MO_WEBUI_MASTER_KEY_FILE", raising=False)
    state_db = tmp_path / "data" / "state.db"
    key, weak = webui_settings._load_master_key(state_db)
    assert key and not weak
    _cert, key_path = webui_settings._ensure_ssl_cert(state_db)

    master_key_path = state_db.parent / ".secrets" / ".master_key"
    assert modes[".master_key"] == 0o600 and modes[key_path.name] == 0o600
    assert master_key_path.stat().st_mode & 0o777 == 0o600
    assert key_path.stat().st_mode & 0o777 == 0o600
