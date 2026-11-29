"""MEALIE_BASE_URL and MEALIE_API_TOKEN aren't read any more: an upgrade saves them under the new names once, and anyone still setting them is told (#241)."""
from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from cookdex import config
from tests.webapp import BASE, OWNER, make_app
from tests.webapp import CSRF as _CSRF
from tests.webapp import login_as as login


def test_the_hint_names_only_what_is_set() -> None:
    assert config.retired_mealie_env_hint({}) == ""
    assert config.retired_mealie_env_hint({"MEALIE_BASE_URL": "  "}) == ""
    one = config.retired_mealie_env_hint({"MEALIE_API_TOKEN": "abc"})
    assert one.startswith("MEALIE_API_TOKEN is set but no longer read. Use MEALIE_API_KEY")
    both = config.retired_mealie_env_hint({"MEALIE_BASE_URL": "http://m", "MEALIE_API_TOKEN": "abc"})
    assert "MEALIE_BASE_URL and MEALIE_API_TOKEN are set" in both
    assert "MEALIE_URL and MEALIE_API_KEY" in both


def test_the_old_names_are_still_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEALIE_URL", raising=False)
    monkeypatch.delenv("MEALIE_API_KEY", raising=False)
    monkeypatch.setenv("MEALIE_BASE_URL", "http://mealie.lan:9000")
    monkeypatch.setenv("MEALIE_API_TOKEN", "old-token")
    with pytest.raises(RuntimeError, match="MEALIE_BASE_URL and MEALIE_API_TOKEN are set but no longer read"):
        config.resolve_mealie_url()
    with pytest.raises(RuntimeError, match="no longer read"):
        config.resolve_mealie_api_key()


def test_startup_and_the_connection_test_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A weak master key: the old token can't be saved, so it stays unread.
    app = make_app(tmp_path, monkeypatch, MEALIE_URL=None, MEALIE_API_KEY=None, MEALIE_API_TOKEN="abc", MO_WEBUI_MASTER_KEY="changeme")[0]
    with TestClient(app) as client:
        assert "[warn] MEALIE_API_TOKEN is set but no longer read" in capsys.readouterr().out
        login(client, *OWNER)
        tested = client.post(f"{BASE}/settings/test/mealie", json={}, headers=_CSRF)
        assert tested.status_code == 200
        assert tested.json()["ok"] is False
        assert "MEALIE_API_TOKEN is set but no longer read" in tested.json()["detail"]


def _install_from_2026_11_4(tmp_path: Path) -> None:
    """A state.db as 2026.11.4 left it: the environment import already ran,
    and nothing saved for Mealie because the compose file used the old names."""
    from cookdex.webui_server.settings_migration import MIGRATION_DOC
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize([])
    state.set_document(MIGRATION_DOC, {"imported": [], "folded_db": False, "skipped_secrets": [], "at": "2026-11-28T12:00:00Z"})
    state.close()


_OLD_NAMES = {"MO_WEBUI_MASTER_KEY": Fernet.generate_key().decode(), "MEALIE_URL": None, "MEALIE_API_KEY": None, "MEALIE_BASE_URL": "http://mealie.lan:9000/", "MEALIE_API_TOKEN": "old-token"}


def _saved(app) -> tuple[dict, dict]:
    services = app.state.services
    secrets = {key: services.cipher.decrypt(value) for key, value in services.state.list_encrypted_secrets().items()}
    return services.state.list_settings(), secrets


def test_an_upgrade_saves_the_old_names_under_the_new_ones_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_from_2026_11_4(tmp_path)
    app = make_app(tmp_path, monkeypatch, **_OLD_NAMES)[0]
    with TestClient(app) as client:
        out = capsys.readouterr().out
        settings, secrets = _saved(app)
        assert settings["MEALIE_URL"] == "http://mealie.lan:9000/api"
        assert secrets["MEALIE_API_KEY"] == "old-token"
        assert "MEALIE_BASE_URL and MEALIE_API_TOKEN were copied into Settings as MEALIE_URL and MEALIE_API_KEY" in out
        assert "no longer read" not in out
        login(client, *OWNER)
        page = client.get(f"{BASE}/settings").json()
        assert page["renamed_from_environment"]["imported"] == ["MEALIE_URL", "MEALIE_API_KEY"]

    # The second start changes nothing, even with a different old value set.
    monkeypatch.setenv("MEALIE_API_TOKEN", "another-token")
    again = make_app(tmp_path, monkeypatch, MO_WEBUI_MASTER_KEY=_OLD_NAMES["MO_WEBUI_MASTER_KEY"])[0]
    with TestClient(again):
        assert _saved(again) == (settings, secrets)
        assert "copied into Settings" in capsys.readouterr().out  # still says the line can go


def test_a_new_name_already_set_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _install_from_2026_11_4(tmp_path)
    app = make_app(tmp_path, monkeypatch, **{**_OLD_NAMES, "MEALIE_API_KEY": "new-key"})[0]
    with TestClient(app):
        out = capsys.readouterr().out
        settings, secrets = _saved(app)
        assert settings["MEALIE_URL"] == "http://mealie.lan:9000/api"
        assert "MEALIE_API_KEY" not in secrets  # the environment's new name is used as it is
        assert "MEALIE_API_TOKEN is ignored because MEALIE_API_KEY is set" in out


def test_a_weak_master_key_leaves_the_token_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_from_2026_11_4(tmp_path)
    app = make_app(tmp_path, monkeypatch, **{**_OLD_NAMES, "MO_WEBUI_MASTER_KEY": "changeme"})[0]
    with TestClient(app):
        out = capsys.readouterr().out
        settings, secrets = _saved(app)
        assert settings["MEALIE_URL"] == "http://mealie.lan:9000/api"
        assert secrets == {}
        record = app.state.services.state.get_document("settings_retired_mealie_import")
        assert record["skipped_secrets"] == ["MEALIE_API_KEY"]
        assert "MEALIE_API_TOKEN is set but no longer read" in out
