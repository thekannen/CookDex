"""S6, S9: request body limit and security headers."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cookdex.webui_server.app import MAX_API_BODY_BYTES
from tests.webapp import BASE, make_app
from tests.webapp import CSRF as _CSRF

LOGIN = f"{BASE}/auth/login"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with TestClient(make_app(tmp_path, monkeypatch, WEB_SSL="false")[0]) as client:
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
    with TestClient(make_app(tmp_path, monkeypatch, WEB_SSL="true")[0]) as client:
        response = client.get(f"{BASE}/health")
    assert response.headers["strict-transport-security"].startswith("max-age=")


def test_a_chunked_body_with_a_small_content_length_is_still_counted() -> None:
    """R5: with both headers the chunked body was delivered uncounted."""
    import asyncio

    from cookdex.webui_server.app import BodySizeLimitMiddleware

    seen = {"bytes": 0}

    async def app(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            seen["bytes"] += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    chunks = [b"x" * 1024 for _ in range(4)]
    messages = [{"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1} for i, chunk in enumerate(chunks)]
    sent: list[dict] = []

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": "/cookdex/api/v1/auth/login", "method": "POST",
             "headers": [(b"content-length", b"10"), (b"transfer-encoding", b"chunked")]}
    asyncio.run(BodySizeLimitMiddleware(app, max_bytes=2048)(scope, receive, send))
    assert sent[0]["status"] == 413
    assert seen["bytes"] <= 2048
