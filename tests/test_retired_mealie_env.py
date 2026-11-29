"""MEALIE_BASE_URL and MEALIE_API_TOKEN aren't read any more; anyone still setting them is told (#241)."""
from __future__ import annotations

from pathlib import Path

import pytest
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
    app = make_app(tmp_path, monkeypatch, MEALIE_URL=None, MEALIE_API_KEY=None, MEALIE_BASE_URL="http://mealie.lan:9000")[0]
    with TestClient(app) as client:
        assert "[warn] MEALIE_BASE_URL is set but no longer read" in capsys.readouterr().out
        login(client, *OWNER)
        tested = client.post(f"{BASE}/settings/test/mealie", json={}, headers=_CSRF)
        assert tested.status_code == 200
        assert tested.json()["ok"] is False
        assert "MEALIE_BASE_URL is set but no longer read" in tested.json()["detail"]
