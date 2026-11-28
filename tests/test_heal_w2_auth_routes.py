"""T11: signed-out, stale and under-privileged requests are refused on every route."""
from __future__ import annotations

import importlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from cookdex.webui_server.deps import require_editor_session, require_owner_session, require_session
from cookdex.webui_server.security import hash_password
from tests.test_webui_app import _CSRF, _seed_config_root

BASE = "/cookdex/api/v1"
OWNER = ("admin", "Secret-pass1")
EDITOR = ("cook", "Editor-pass1")


def make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str):
    config_root = tmp_path / "repo"
    _seed_config_root(config_root)
    values = {
        "MO_WEBUI_MASTER_KEY": Fernet.generate_key().decode("utf-8"),
        "WEB_BOOTSTRAP_PASSWORD": OWNER[1],
        "WEB_BOOTSTRAP_USER": OWNER[0],
        "WEB_STATE_DB_PATH": str(tmp_path / "state.db"),
        "WEB_BASE_PATH": "/cookdex",
        "WEB_CONFIG_ROOT": str(config_root),
        "WEB_COOKIE_SECURE": "false",
        "MEALIE_URL": "http://127.0.0.1:9/api",
        "MEALIE_API_KEY": "placeholder",
        **env,
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    app_module = importlib.import_module("cookdex.webui_server.app")
    importlib.reload(app_module)
    return app_module.create_app()


def login(client: TestClient, username: str, password: str) -> None:
    response = client.post(f"{BASE}/auth/login", json={"username": username, "password": password}, headers=_CSRF)
    assert response.status_code == 200, response.text


def _needs(route: APIRoute) -> str:
    """'owner', 'editor', 'session' or 'public', from the route's dependencies."""
    found: set[str] = set()

    def walk(dependant) -> None:
        for dep in dependant.dependencies:
            if dep.call is require_owner_session:
                found.add("owner")
            elif dep.call is require_editor_session:
                found.add("editor")
            elif dep.call is require_session:
                found.add("session")
            walk(dep)

    walk(route.dependant)
    for level in ("owner", "editor", "session"):
        if level in found:
            return level
    return "public"


def _walk(routes, prefix: str = ""):
    """Every APIRoute with its full path, through included routers on any FastAPI version."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route
        elif hasattr(route, "original_router"):  # FastAPI's _IncludedRouter
            yield from _walk(route.original_router.routes, prefix + route.include_context.prefix)


def _api_routes(app) -> list[tuple[str, str, str]]:
    routes = []
    for full_path, route in _walk(app.routes):
        if not full_path.startswith(BASE):
            continue
        path = re.sub(r"\{[^}]+\}", "1", full_path)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            routes.append((method, path, _needs(route)))
    return routes


PUBLIC = {
    ("GET", f"{BASE}/auth/bootstrap-status"),
    ("POST", f"{BASE}/auth/login"),
    ("POST", f"{BASE}/auth/register"),
    ("GET", f"{BASE}/health"),
}


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    return make_app(tmp_path, monkeypatch)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        app.state.services.state.upsert_user(EDITOR[0], hash_password(EDITOR[1]), role="editor")
        yield client


def test_only_the_documented_routes_are_public(app, client) -> None:
    public = {(method, path) for method, path, needs in _api_routes(app) if needs == "public"}
    assert public == PUBLIC


def test_every_signed_in_route_answers_401_when_signed_out(app, client) -> None:
    routes = [(m, p) for m, p, needs in _api_routes(app) if needs != "public"]
    assert len(routes) > 50
    failures = []
    for method, path in routes:
        response = client.request(method, path, headers=_CSRF, json={})
        if response.status_code != 401:
            failures.append((method, path, response.status_code))
    assert failures == []


def test_every_owner_route_answers_403_to_an_editor(app, client) -> None:
    routes = [(m, p) for m, p, needs in _api_routes(app) if needs == "owner"]
    assert len(routes) > 10
    login(client, *EDITOR)
    failures = []
    for method, path in routes:
        response = client.request(method, path, headers=_CSRF, json={})
        if response.status_code != 403:
            failures.append((method, path, response.status_code))
    assert failures == []


def test_state_changing_requests_need_the_csrf_header(app, client) -> None:
    login(client, *OWNER)
    checked = 0
    for method, path, _needs_level in _api_routes(app):
        if method not in {"PUT", "PATCH", "DELETE"}:
            continue
        response = client.request(method, path, json={})
        assert response.status_code == 403, (method, path)
        assert response.json()["detail"] == "CSRF validation failed"
        checked += 1
    assert checked > 5


def _session_status(client: TestClient) -> int:
    return client.get(f"{BASE}/auth/session").status_code


def test_bad_and_stale_sessions_are_401(app, client) -> None:
    services = app.state.services
    cookie = services.settings.cookie_name
    if True:
        assert _session_status(client) == 401  # no cookie

        client.cookies.set(cookie, "garbage-token", path="/cookdex")
        assert _session_status(client) == 401

        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        services.state.create_session(token="expired-token", username=OWNER[0], expires_at=past)
        client.cookies.set(cookie, "expired-token", path="/cookdex")
        assert _session_status(client) == 401

        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        services.state.create_session(token="orphan-token", username=EDITOR[0], expires_at=future)
        with services.state._connect() as conn:  # the user is gone, the session row isn't
            conn.execute("DELETE FROM users WHERE username = ?;", (EDITOR[0],))
        client.cookies.set(cookie, "orphan-token", path="/cookdex")
        assert _session_status(client) == 401

        client.cookies.clear()
        login(client, *OWNER)
        token = client.cookies.get(cookie)
        assert _session_status(client) == 200
        assert client.post(f"{BASE}/auth/logout", headers=_CSRF).status_code == 200
        client.cookies.set(cookie, token, path="/cookdex")
        assert _session_status(client) == 401
