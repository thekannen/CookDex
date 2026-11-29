"""S6, S9: request body limit and security headers."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cookdex.webui_server.app import MAX_API_BODY_BYTES
from tests.test_heal_w2_auth_routes import BASE, make_app
from tests.test_webui_app import _CSRF

LOGIN = f"{BASE}/auth/login"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with TestClient(make_app(tmp_path, monkeypatch, WEB_SSL="false")) as client:
        yield client


def test_a_declared_body_over_the_limit_is_413(client) -> None:
    body = b'{"username": "admin", "password": "' + b"x" * MAX_API_BODY_BYTES + b'"}'
    response = client.post(LOGIN, content=body, headers={**_CSRF, "Content-Type": "application/json"})
    assert response.status_code == 413


def test_a_streamed_body_over_the_limit_is_413(client) -> None:
    def chunks():
        yield b'{"username": "admin", "password": "'
        for _ in range(3):
            yield b"x" * (MAX_API_BODY_BYTES // 2)
        yield b'"}'

    # A generator body is sent chunked, with no Content-Length.
    response = client.post(LOGIN, content=chunks(), headers={**_CSRF, "Content-Type": "application/json"})
    assert response.status_code == 413


def test_a_normal_body_is_unaffected(client) -> None:
    response = client.post(LOGIN, json={"username": "admin", "password": "wrong-pass1"}, headers=_CSRF)
    assert response.status_code == 401


def test_csp_and_no_hsts_without_tls(client) -> None:
    response = client.get(f"{BASE}/health")
    csp = response.headers["content-security-policy"]
    assert "base-uri 'self'" in csp and "form-action 'self'" in csp
    assert "strict-transport-security" not in response.headers


def test_hsts_when_tls_is_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(make_app(tmp_path, monkeypatch, WEB_SSL="true")) as client:
        response = client.get(f"{BASE}/health")
    assert response.headers["strict-transport-security"].startswith("max-age=")
