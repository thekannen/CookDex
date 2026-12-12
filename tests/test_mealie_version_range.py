"""CookDex warns when Mealie is outside the tested range README.md shows (#241)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from cookdex.providers import mealie as mealie_provider
from cookdex.webui_server.routers import settings_api
from tests.fakes import FakeResponse

README = Path(__file__).resolve().parents[1] / "README.md"


def test_readme_shows_the_tested_range_the_code_uses() -> None:
    text = README.read_text(encoding="utf-8")
    match = re.search(r'alt="Mealie (\d+)\.(\d+) to (\d+)\.(\d+)"', text)
    assert match, "README.md lost its Mealie version badge"
    low_major, low_minor, high_major, high_minor = map(int, match.groups())
    assert mealie_provider.TESTED_VERSIONS == ((low_major, low_minor), (high_major, high_minor))
    # The badge image spells the same range.
    assert f"Mealie-{low_major}.{low_minor}%E2%80%93{high_major}.{high_minor}" in text


@pytest.mark.parametrize("version", ["3.21.0", "v3.25.1", "3.31", "3.32.0", "v3.32.1", "v3.33.0", "3.33.2", "nightly", ""])
def test_tested_or_unknown_versions_get_no_note(version: str) -> None:
    assert mealie_provider.untested_version_note(version) == ""


@pytest.mark.parametrize("version", ["3.20.2", "v3.34.0", "4.0.0", "2.8"])
def test_versions_outside_the_range_get_a_note(version: str) -> None:
    note = mealie_provider.untested_version_note(version)
    assert f"tested with Mealie {mealie_provider.tested_range_text()}" in note
    assert version in note


def test_the_connection_test_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, allow_private=False: url)

    def fake_request(self, method, path, **_kwargs):
        if path == "/users/self":
            return FakeResponse(200, {"id": "u", "username": "cook"})
        return FakeResponse(200, {"version": "v3.40.0"})

    monkeypatch.setattr(settings_api.MealieApiClient, "request", fake_request)
    ok, detail, capabilities = settings_api._test_mealie_connection("http://mealie.lan:9000", "token")
    assert ok and capabilities["version"] == "v3.40.0"
    assert "Connected to Mealie v3.40.0 as cook." in detail
    assert "tested with Mealie 3.21 to 3.33" in detail


def test_the_status_check_carries_the_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from cookdex.providers import ProviderInfo
    from cookdex.webui_server.routers import provider as provider_router
    from tests.webapp import BASE, OWNER, make_app
    from tests.webapp import login_as as login

    class _Provider:
        def health(self):
            return ProviderInfo(kind="mealie", name="Mealie", version="3.40.0", user="cook",
                                version_note=mealie_provider.untested_version_note("3.40.0"))

    monkeypatch.setattr(provider_router, "get_provider", lambda _env: _Provider())
    monkeypatch.setitem(provider_router._status_cache, "value", None)
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login(client, *OWNER)
        status = client.get(f"{BASE}/provider/status").json()
    assert status["ok"] is True
    assert "tested with Mealie 3.21 to 3.33" in status["version_note"]


def test_health_reports_the_note() -> None:
    class _Client:
        def request_json(self, method, path, **_kw):
            return {"id": "u", "username": "cook"}

        def get_about(self):
            return {"version": "v3.40.0"}

    info = mealie_provider.MealieProvider(_Client()).health()
    assert info.version == "v3.40.0"
    assert "tested with Mealie 3.21 to 3.33" in info.version_note
