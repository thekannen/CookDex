"""Settings saves check every value they can, and trim what they store (#241)."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from tests.webapp import BASE, OWNER, make_app
from tests.webapp import CSRF as _CSRF
from tests.webapp import login_as as login


@contextmanager
def _owner(app) -> Iterator[TestClient]:
    with TestClient(app) as client:
        login(client, *OWNER)
        yield client


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("DREDGER_TARGET_LANGUAGE", "klingon"),
        ("UPDATE_CHECK_ENABLED", "maybe"),
        ("MEALIE_MAX_PARALLEL_REQUESTS", "lots"),
        ("MEALIE_MAX_PARALLEL_REQUESTS", "0"),
        ("MEALIE_MAX_PARALLEL_REQUESTS", "33"),
        ("DELETED_RECIPES_KEEP_DAYS", "3651"),
        ("MEALIE_BACKUP_TIMEOUT_MINUTES", "241"),
        ("OLLAMA_NUM_CTX", "2k"),
        ("DREDGER_CRAWL_DELAY", "-1"),
        ("DREDGER_CRAWL_DELAY", "nan"),
        ("DREDGER_CRAWL_DELAY", "inf"),
        ("DREDGER_CRAWL_DELAY", "1e999"),
        ("OLLAMA_NUM_PREDICT", "-2"),
        ("OLLAMA_NUM_THREAD", "-1"),
        ("OLLAMA_URL", "host.docker.internal:11434"),
        ("OLLAMA_URL", "http://ollama:port/api"),
        ("OLLAMA_URL", "http://metadata.google.internal/api"),
        ("OPENAI_BASE_URL", "litellm:4000/v1"),
        ("MEALIE_URL", "mealie.lan"),
        ("MEALIE_DB_URL", "mysql://mealie:pw@db.lan/mealie"),
    ],
)
def test_a_value_jobs_cannot_use_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: str) -> None:
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        before = app.state.services.state.list_settings()
        before_secrets = app.state.services.state.list_encrypted_secrets()
        response = client.put(f"{BASE}/settings", json={"env": {key: value}}, headers=_CSRF)
        assert response.status_code == 422, response.text
        if key != "MEALIE_DB_URL":  # its message explains the format instead
            assert key in response.json()["detail"]
        assert app.state.services.state.list_settings() == before
        assert app.state.services.state.list_encrypted_secrets() == before_secrets


def test_good_values_are_saved_trimmed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        response = client.put(
            f"{BASE}/settings",
            json={
                "env": {
                    "DREDGER_TARGET_LANGUAGE": " DE ",
                    "MEALIE_MAX_PARALLEL_REQUESTS": " 4\n",
                    "DREDGER_CRAWL_DELAY": "1.5",
                    "AI_BATCH_HEARTBEAT_SECONDS": "0",
                    # Ollama reads these as "no limit" and "decide yourself".
                    "OLLAMA_NUM_PREDICT": "-1",
                    "OLLAMA_NUM_THREAD": "0",
                    # Saved without a DNS lookup: Ollama may be off, or only
                    # resolvable from inside the container.
                    "OLLAMA_URL": " http://ollama.invalid:11434 ",
                    "OPENAI_MODEL": " gpt-4o-mini ",
                }
            },
            headers=_CSRF,
        )
        assert response.status_code == 200, response.text
    stored = app.state.services.state.list_settings()
    assert stored["DREDGER_TARGET_LANGUAGE"] == "de"
    assert stored["MEALIE_MAX_PARALLEL_REQUESTS"] == "4"
    assert stored["DREDGER_CRAWL_DELAY"] == "1.5"
    assert stored["AI_BATCH_HEARTBEAT_SECONDS"] == "0"
    assert (stored["OLLAMA_NUM_PREDICT"], stored["OLLAMA_NUM_THREAD"]) == ("-1", "0")
    assert stored["OLLAMA_URL"] == "http://ollama.invalid:11434"
    assert stored["OPENAI_MODEL"] == "gpt-4o-mini"


@pytest.mark.parametrize("section", ["env", "secrets"])
def test_pasted_keys_are_trimmed_by_the_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: str) -> None:
    app = make_app(tmp_path, monkeypatch, MO_WEBUI_MASTER_KEY=Fernet.generate_key().decode())[0]
    with _owner(app) as client:
        response = client.put(
            f"{BASE}/settings", json={section: {"OPENAI_API_KEY": "  sk-pasted-key\n"}}, headers=_CSRF
        )
        assert response.status_code == 200, response.text
    services = app.state.services
    stored = services.state.list_encrypted_secrets()["OPENAI_API_KEY"]
    assert services.cipher.decrypt(stored) == "sk-pasted-key"


def test_the_settings_section_is_trimmed_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Values sent under 'settings' (not only 'env') are checked and trimmed."""
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        response = client.put(f"{BASE}/settings", json={"settings": {"OPENAI_MODEL": "  gpt-4o-mini \n"}}, headers=_CSRF)
        assert response.status_code == 200, response.text
        refused = client.put(f"{BASE}/settings", json={"settings": {"MEALIE_MAX_PARALLEL_REQUESTS": "99"}}, headers=_CSRF)
        assert refused.status_code == 422
    assert app.state.services.state.list_settings()["OPENAI_MODEL"] == "gpt-4o-mini"


@pytest.mark.parametrize("nothing", [None, "", "  "])
def test_a_saved_number_can_be_cleared_back_to_its_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nothing) -> None:
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        state = app.state.services.state
        for section in ("settings", "env"):
            saved = client.put(f"{BASE}/settings", json={"settings": {"DELETED_RECIPES_KEEP_DAYS": 7}}, headers=_CSRF)
            assert saved.status_code == 200 and state.list_settings()["DELETED_RECIPES_KEEP_DAYS"] == "7"
            cleared = client.put(f"{BASE}/settings", json={section: {"DELETED_RECIPES_KEEP_DAYS": nothing}}, headers=_CSRF)
            assert cleared.status_code == 200, cleared.text
            assert "DELETED_RECIPES_KEEP_DAYS" not in state.list_settings()


def test_a_save_that_fails_partway_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new address without the step that forgets its old key would send that key there."""
    app = make_app(tmp_path, monkeypatch)[0]
    with _owner(app) as client:
        state = app.state.services.state
        before = state.list_settings(), state.list_encrypted_secrets()

        def full_disk(*_args) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(state, "delete_secret", full_disk)
        with pytest.raises(OSError):
            client.put(f"{BASE}/settings", json={"env": {"MEALIE_URL": "http://127.0.0.1:10/api"}}, headers=_CSRF)
        assert (state.list_settings(), state.list_encrypted_secrets()) == before
