"""Discover's suggested-source updates and its responsible-use acceptance."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cookdex.recipe_dredger import sites as suggested
from cookdex.recipe_dredger.storage import DredgerStore

from tests.webapp import CSRF as _CSRF
from tests.webapp import login as _login
from tests.webapp import make_app as _make_app

API = "/cookdex/api/v1"


def _app(tmp_path: Path, monkeypatch):
    from cookdex.webui_server.routers import discover

    store = DredgerStore(tmp_path / "dredger.db")
    monkeypatch.setattr(discover, "_get_dredger_store", lambda: store)
    app, _ = _make_app(tmp_path, monkeypatch)
    return app, store


def test_fresh_install_gets_every_suggestion_and_no_update(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        body = client.get(f"{API}/discover").json()
    assert body["total"] == len(suggested.load_default_sites())
    assert body["suggestions_update"] is None


DEFAULTS = [
    {"url": "https://old-favourite.example", "group": "General", "terms": {"verdict": "no-terms", "checked": "2026-11-24"}},
    {"url": "https://new-one.example", "group": "Asian", "added": "2026-11-24", "terms": {"verdict": "no-terms", "checked": "2026-11-24"}},
    {"url": "https://new-two.example", "group": "Baking", "added": "2026-11-24", "terms": {"verdict": "ai-only", "checked": "2026-11-24"}},
]
RETIRED = [{"url": "https://banned.example", "reason": "terms", "retired": "2026-11-24"}]


def _fixed_lists(monkeypatch):
    monkeypatch.setattr(suggested, "load_default_sites", lambda: [dict(e) for e in DEFAULTS])
    monkeypatch.setattr(suggested, "load_retired_sites", lambda: [dict(e) for e in RETIRED])


def test_older_install_is_offered_new_and_retired_sources_without_changes(tmp_path, monkeypatch):
    _fixed_lists(monkeypatch)
    app, store = _app(tmp_path, monkeypatch)
    retired = RETIRED[0]
    kept = DEFAULTS[0]
    store.seed_defaults([{"url": retired["url"], "group": "General"}, kept], enabled=True)
    with TestClient(app) as client:
        _login(client)
        update = client.get(f"{API}/discover").json()["suggestions_update"]
        assert [item["url"] for item in update["retired"]] == [retired["url"].rstrip("/")]
        assert update["retired"][0]["reason_text"]
        new_urls = {item["url"] for item in update["new"]}
        assert kept["url"] not in new_urls
        assert new_urls == {"https://new-one.example", "https://new-two.example"}
        # Showing the update changes nothing.
        assert store.sites_count() == 2

        choice = sorted(new_urls)[:2]
        result = client.post(
            f"{API}/discover/suggestions", headers=_CSRF,
            json={"add": choice, "remove_ids": [update["retired"][0]["id"]]},
        ).json()
        assert result == {"added": 2, "removed": 1}
        sites = {site["url"]: site for site in store.get_all_sites()}
        assert set(choice) <= set(sites)
        assert not any(sites[url]["enabled"] for url in choice)  # added switched off
        assert retired["url"].rstrip("/") not in sites
        assert client.get(f"{API}/discover").json()["suggestions_update"] is None


def test_dismissing_keeps_retired_sources(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch)
    retired = suggested.load_retired_sites()[0]
    store.seed_defaults([{"url": retired["url"], "group": "General"}], enabled=True)
    with TestClient(app) as client:
        _login(client)
        assert client.post(f"{API}/discover/suggestions", headers=_CSRF, json={}).json() == {"added": 0, "removed": 0}
        assert client.get(f"{API}/discover").json()["suggestions_update"] is None
    assert store.sites_count() == 1


def test_suggestions_route_only_removes_retired_sources(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch)
    site_id = store.add_site("https://my-own-blog.example")
    with TestClient(app) as client:
        _login(client)
        client.post(f"{API}/discover/suggestions", headers=_CSRF, json={"remove_ids": [site_id]})
    assert store.sites_count() == 1


def test_discover_runs_wait_for_owner_acceptance(tmp_path, monkeypatch):
    app, _store = _app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        body = client.get(f"{API}/discover").json()["responsible_use"]
        assert body["accepted"] is False and body["can_accept"] is True

        refused = client.post(f"{API}/runs", headers=_CSRF, json={"task_id": "recipe-dredger", "options": {"dry_run": True}})
        assert refused.status_code == 409
        assert "responsible-use" in refused.json()["detail"]

        workflow = {"workflow": {"name": "Weekly", "steps": [{"task_id": "recipe-dredger", "options": {}}]}}
        refused = client.post(f"{API}/runs", headers=_CSRF, json={"task_id": "workflow", "options": workflow})
        assert refused.status_code == 409

        accepted = client.post(f"{API}/discover/responsible-use", headers=_CSRF).json()
        assert accepted["accepted"] is True and accepted["accepted_by"] == "admin"
        body = client.get(f"{API}/discover").json()["responsible_use"]
        assert body["accepted"] is True and body["accepted_at"]
        tasks = {t["task_id"]: t for t in client.get(f"{API}/tasks").json()["items"]}
        assert tasks["recipe-dredger"]["available"] is True



def test_only_changes_since_the_last_look_are_offered(tmp_path, monkeypatch):
    lists = [
        {"url": "https://seen.example", "group": "General", "added": "2026-10-01"},
        {"url": "https://fresh.example", "group": "General", "added": "2026-11-24"},
    ]
    monkeypatch.setattr(suggested, "load_default_sites", lambda: [dict(e) for e in lists])
    monkeypatch.setattr(suggested, "load_retired_sites", lambda: [])
    app, store = _app(tmp_path, monkeypatch)
    store.add_site("https://my-own.example")
    with TestClient(app) as client:
        _login(client)
        app.state.services.state.set_document("discover_suggestions_seen", {"version": "2026-10-01"})
        update = client.get(f"{API}/discover").json()["suggestions_update"]
    assert [item["url"] for item in update["new"]] == ["https://fresh.example"]


def test_suggestions_only_add_listed_sites(tmp_path, monkeypatch):
    _fixed_lists(monkeypatch)
    app, store = _app(tmp_path, monkeypatch)
    store.add_site("https://my-own.example")
    with TestClient(app) as client:
        _login(client)
        client.post(f"{API}/discover/suggestions", headers=_CSRF, json={"add": ["https://not-suggested.example"]})
    assert {site["url"] for site in store.get_all_sites()} == {"https://my-own.example"}


def test_an_editor_cant_accept_the_terms(tmp_path, monkeypatch):
    from tests.webapp import login_as as _login_as

    app, _store = _app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        made = client.post("/cookdex/api/v1/users", headers=_CSRF,
                           json={"username": "editor1", "password": "Editor-pass1", "role": "editor", "force_reset": False})
        assert made.status_code in (200, 201), made.text
    with TestClient(app) as client:
        _login_as(client, "editor1", "Editor-pass1")
        assert client.get(f"{API}/discover").json()["responsible_use"]["can_accept"] is False
        assert client.post(f"{API}/discover/responsible-use", headers=_CSRF).status_code == 403


def test_terms_status_and_accepting_what_was_shown(tmp_path, monkeypatch):
    from cookdex.webui_server import responsible_use

    app, _store = _app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        status = client.get(f"{API}/discover/responsible-use").json()
        assert status["accepted"] is False and status["terms"]["points"]
        assert status["terms_sha256"] == responsible_use.terms_hash()

        stale = client.post(f"{API}/discover/responsible-use", headers=_CSRF, json={"terms_sha256": "0" * 64})
        assert stale.status_code == 409
        ok = client.post(f"{API}/discover/responsible-use", headers=_CSRF, json={"terms_sha256": status["terms_sha256"]})
        assert ok.status_code == 200
        assert client.get(f"{API}/discover/responsible-use").json()["accepted"] is True
