from __future__ import annotations

import pytest

from cookdex.webui_server.routers import settings_api
from cookdex.webui_server.settings import _int_env


def test_int_env_clamps_below_minimum(monkeypatch):
    monkeypatch.setenv("WEB_BIND_PORT", "0")
    result = _int_env("WEB_BIND_PORT", 4820, min_val=1, max_val=65535)
    assert result == 1


def test_int_env_clamps_above_maximum(monkeypatch):
    monkeypatch.setenv("WEB_BIND_PORT", "99999")
    result = _int_env("WEB_BIND_PORT", 4820, min_val=1, max_val=65535)
    assert result == 65535


def test_int_env_returns_default_when_unset(monkeypatch):
    monkeypatch.delenv("WEB_BIND_PORT", raising=False)
    result = _int_env("WEB_BIND_PORT", 4820, min_val=1, max_val=65535)
    assert result == 4820


def test_int_env_accepts_valid_value(monkeypatch):
    monkeypatch.setenv("WEB_BIND_PORT", "8080")
    result = _int_env("WEB_BIND_PORT", 4820, min_val=1, max_val=65535)
    assert result == 8080


def test_ollama_connection_validation_error_returns_failure(monkeypatch):
    def fail_validation(url: str, *, allow_private: bool = False) -> str:
        raise ValueError("Could not resolve hostname: host.docker.internal")

    monkeypatch.setattr(settings_api, "_validate_service_url", fail_validation)

    ok, detail = settings_api._test_ollama_connection("http://host.docker.internal:11434", "llama3")

    assert ok is False
    assert detail == "Ollama URL is invalid or unreachable."
    assert "Could not resolve hostname" not in detail
    assert "host.docker.internal" not in detail


def test_dredger_site_validation_error_is_sanitized(monkeypatch):
    def fail_validation(url: str, *, allow_private: bool = False) -> str:
        raise ValueError("Could not resolve hostname: internal.corp.example")

    monkeypatch.setattr(settings_api, "_validate_service_url", fail_validation)

    result = settings_api._validate_dredger_site_url("http://internal.corp.example")

    assert result["reachable"] is False
    assert result["error"] == "Site URL is invalid or points to a blocked address."
    assert "Could not resolve hostname" not in result["error"]
    assert "internal.corp.example" not in result["error"]


def test_build_runtime_env_ignores_non_catalog_keys(tmp_path):
    """Stored settings/secrets reach task subprocesses — only catalog keys may."""
    from cryptography.fernet import Fernet

    from cookdex.webui_server.deps import build_runtime_env
    from cookdex.webui_server.security import SecretCipher
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["mealie-backup"])
    cipher = SecretCipher(Fernet.generate_key().decode())

    state.set_settings({"PATH": "/tmp/attacker/bin", "PYTHONPATH": "/tmp/attacker/lib"})
    state.set_secret("LD_PRELOAD", cipher.encrypt("/tmp/attacker/evil.so"))

    env = build_runtime_env(state, cipher)

    assert env.get("PATH") != "/tmp/attacker/bin"
    assert "PYTHONPATH" not in env
    assert "LD_PRELOAD" not in env


def test_verify_password_or_dummy_spends_work_on_unknown_user():
    """Unknown usernames must not return faster than known ones."""
    import time

    from cookdex.webui_server.security import hash_password, verify_password_or_dummy

    encoded = hash_password("correct horse battery staple")

    start = time.perf_counter()
    assert verify_password_or_dummy("wrong", encoded) is False
    known_elapsed = time.perf_counter() - start

    start = time.perf_counter()
    assert verify_password_or_dummy("wrong", None) is False
    unknown_elapsed = time.perf_counter() - start

    # Without the dummy verify the unknown-user path is orders of magnitude
    # faster; allow generous slack for scheduling noise.
    assert unknown_elapsed > known_elapsed / 4


def test_verify_password_rejects_corrupt_hash_without_raising():
    from cookdex.webui_server.security import verify_password

    assert verify_password("x", "pbkdf2_sha256$390000$not-base64!$also-bad!") is False
    assert verify_password("x", "pbkdf2_sha256$notanint$AAAA$AAAA") is False
    assert verify_password("x", "garbage") is False


def test_session_tokens_are_stored_hashed(tmp_path):
    import sqlite3

    from cookdex.webui_server.migrations import hash_token
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["mealie-backup"])
    state.create_user("sam", "pbkdf2_sha256$1$AAAA$AAAA", role="owner")
    state.create_session(token="secret-token", username="sam", expires_at="2999-01-01T00:00:00Z")
    stored = sqlite3.connect(tmp_path / "state.db").execute("SELECT token FROM sessions").fetchone()[0]
    assert stored == hash_token("secret-token") and "secret-token" not in stored
    assert state.get_session("secret-token")["username"] == "sam"
    assert state.get_session(stored) is None  # the stored value itself doesn't sign in
    state.delete_sessions_for_user("sam", except_token="secret-token")
    assert state.get_session("secret-token") is not None
    state.delete_session("secret-token")
    assert state.get_session("secret-token") is None


def test_existing_sign_ins_survive_the_hashing_migration(tmp_path):
    import sqlite3

    from cookdex.webui_server import migrations
    from cookdex.webui_server.state import StateStore

    db = tmp_path / "state.db"
    migrations.migrate(str(db), migrations.MIGRATIONS[:2])
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO users(username, password_hash, created_at, role) VALUES('sam', 'x', 'now', 'owner')")
    conn.execute("INSERT INTO sessions VALUES('plain-token', 'sam', 'now', '2999-01-01T00:00:00Z')")
    conn.commit()
    conn.close()
    state = StateStore(db)
    state.initialize(["mealie-backup"])
    assert state.get_session("plain-token")["username"] == "sam"


def test_unhandled_errors_answer_without_internals(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from cookdex.webui_server.routers import library
    from tests.webapp import login as _login
    from tests.webapp import make_app as _make_app

    app, _ = _make_app(tmp_path, monkeypatch)

    def boom(_services):
        raise KeyError("/secret/path")

    monkeypatch.setattr(library, "build_library", boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        _login(client)
        response = client.get("/cookdex/api/v1/library")
    assert response.status_code == 500
    assert "secret" not in response.text
    assert response.json()["error"] == "internal_error"


@pytest.mark.parametrize("address", ["http://ollama.test:11434", "http://ollama.test:11434/api", "http://ollama.test:11434/api/tags/"])
def test_ollama_connection_checks_the_api_jobs_use(monkeypatch, address):
    called = []

    class Reply:
        def raise_for_status(self):
            return None

        def json(self):
            return {"models": [{"name": "qwen3:latest"}]}

    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, *, allow_private=False: url)
    monkeypatch.setattr(settings_api.requests, "get", lambda url, **kwargs: called.append(url) or Reply())

    ok, _ = settings_api._test_ollama_connection(address, "qwen3")

    assert ok is True
    assert called == ["http://ollama.test:11434/api/tags"]


class _Answer:
    def __init__(self, status_code: int):
        self.status_code = status_code

    def close(self) -> None:
        pass


def _site_answers(monkeypatch, outcome):
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, **_: url)

    def fake_request(session, method, url, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return _Answer(outcome)

    monkeypatch.setattr(settings_api, "request_with_url_validation", fake_request)


def test_dredger_site_refusal_explains_itself(monkeypatch):
    _site_answers(monkeypatch, 403)
    result = settings_api._validate_dredger_site_url("https://recipes.example")
    assert result["reachable"] is False
    assert result["error"].startswith("This site refused CookDex (HTTP 403).")


def test_dredger_site_not_found_and_busy_messages(monkeypatch):
    _site_answers(monkeypatch, 404)
    assert "Nothing was found at this address (HTTP 404)" in settings_api._validate_dredger_site_url("https://recipes.example")["error"]
    _site_answers(monkeypatch, 429)
    assert "slow down (HTTP 429)" in settings_api._validate_dredger_site_url("https://recipes.example")["error"]


def test_dredger_site_timeout_message(monkeypatch):
    _site_answers(monkeypatch, settings_api.requests.Timeout())
    assert settings_api._validate_dredger_site_url("https://recipes.example")["error"] == "The site took too long to answer. Try again later."
