from __future__ import annotations

from typing import Any

import pytest

from cookdex.webui_server.env_catalog import ENV_SPEC_BY_KEY
from cookdex.webui_server.routers import settings_api


class _Response:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    models = {"data": [{"id": "gpt-4o-mini"}, {"id": "llama3.1:8b"}, {"id": "qwen3"}]}

    def fake_get(url: str, **_kwargs: Any) -> _Response:
        seen.append(url)
        return _Response(models)

    def fake_post(url: str, **_kwargs: Any) -> _Response:
        seen.append(url)
        return _Response({"choices": []})

    monkeypatch.setattr(settings_api.requests, "get", fake_get)
    monkeypatch.setattr(settings_api.requests, "post", fake_post)
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, allow_private=False: url)
    return seen


def test_base_url_is_a_settings_field() -> None:
    spec = ENV_SPEC_BY_KEY["OPENAI_BASE_URL"]
    assert spec.group == "AI"
    assert not spec.secret
    assert spec.default == ""


def test_openai_defaults_to_openai(calls: list[str]) -> None:
    ok, detail = settings_api._test_openai_connection("sk-test", "gpt-4o-mini", "")
    assert ok
    assert detail == "OpenAI API key validated."
    assert settings_api._list_openai_models("sk-test") == ["gpt-4o-mini"]
    assert calls == ["https://api.openai.com/v1/chat/completions", "https://api.openai.com/v1/models"]


def test_compatible_gateway_is_tested_and_listed(calls: list[str]) -> None:
    ok, detail = settings_api._test_openai_connection("sk-test", "qwen3", "http://litellm:4000/v1/")
    assert ok
    assert "litellm:4000" in detail and "qwen3" in detail
    # A gateway's own model names are all listed, not filtered to OpenAI's.
    assert settings_api._list_openai_models("sk-test", "http://litellm:4000/v1") == ["gpt-4o-mini", "llama3.1:8b", "qwen3"]
    assert calls == ["http://litellm:4000/v1/chat/completions", "http://litellm:4000/v1/models"]


def test_rejected_base_url_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(url: str, allow_private: bool = False) -> str:
        raise ValueError("Requests to cloud metadata endpoints are not allowed.")

    monkeypatch.setattr(settings_api, "_validate_service_url", reject)
    ok, detail = settings_api._test_openai_connection("sk-test", "m", "http://169.254.169.254/v1")
    assert not ok
    # A fixed message: the validation error's own text isn't sent back to the browser.
    assert "metadata" not in detail
    assert "invalid or not allowed" in detail
    assert settings_api._list_openai_models("sk-test", "http://169.254.169.254/v1") == []


def test_another_service_needs_a_model_chosen_before_testing(monkeypatch: pytest.MonkeyPatch):
    # OpenAI's default model doesn't exist on Gemini or OpenRouter, so testing
    # without a model would fail with a confusing error from the service.
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, **_: url)
    posted: list[str] = []
    monkeypatch.setattr(settings_api.requests, "post", lambda url, **_: posted.append(url))
    ok, detail = settings_api._test_openai_connection(
        "key", "", "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    assert ok is False and detail.startswith("Choose a model first.")
    assert posted == []


def _record_posts(monkeypatch: pytest.MonkeyPatch, answers: list[_Response]) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> _Response:
        bodies.append(dict(kwargs["json"]))
        return answers.pop(0)

    monkeypatch.setattr(settings_api.requests, "post", fake_post)
    return bodies


def test_connection_test_uses_max_completion_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAI's reasoning models reject max_tokens (B9)."""
    bodies = _record_posts(monkeypatch, [_Response({"choices": []})])
    ok, _detail = settings_api._test_openai_connection("sk-test", "o4-mini", "")
    assert ok
    assert "max_tokens" not in bodies[0]
    assert bodies[0]["max_completion_tokens"] > 0


def test_connection_test_falls_back_to_max_tokens_when_a_gateway_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, allow_private=False: url)
    refused = _Response(
        {"error": {"message": "Unsupported parameter", "param": "max_completion_tokens", "code": "unsupported_parameter"}},
        status_code=400,
    )
    bodies = _record_posts(monkeypatch, [refused, _Response({"choices": []})])
    ok, _detail = settings_api._test_openai_connection("sk-test", "old-model", "http://gateway:4000/v1")
    assert ok
    assert len(bodies) == 2
    assert "max_completion_tokens" not in bodies[1] and bodies[1]["max_tokens"] > 0
