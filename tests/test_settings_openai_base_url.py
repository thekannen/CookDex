from __future__ import annotations

from typing import Any

import pytest

from cookdex.webui_server.env_catalog import ENV_SPEC_BY_KEY
from cookdex.webui_server.routers import settings_api
from tests.fakes import FakeResponse


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    models = {"data": [{"id": "gpt-4o-mini"}, {"id": "llama3.1:8b"}, {"id": "qwen3"}]}

    def fake_get(url: str, **_kwargs: Any) -> FakeResponse:
        seen.append(url)
        return FakeResponse(200, models)

    def fake_post(url: str, **_kwargs: Any) -> FakeResponse:
        seen.append(url)
        return FakeResponse(200, {"choices": []})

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
    # Everything the key can chat with, the default first.
    assert settings_api._list_openai_models("sk-test") == ["gpt-4o-mini", "llama3.1:8b", "qwen3"]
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


def _record_posts(monkeypatch: pytest.MonkeyPatch, answers: list[FakeResponse]) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        bodies.append(dict(kwargs["json"]))
        return answers.pop(0)

    monkeypatch.setattr(settings_api.requests, "post", fake_post)
    return bodies


def test_connection_test_uses_max_completion_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAI's reasoning models reject max_tokens (B9)."""
    bodies = _record_posts(monkeypatch, [FakeResponse(200, {"choices": []})])
    ok, _detail = settings_api._test_openai_connection("sk-test", "o4-mini", "")
    assert ok
    assert "max_tokens" not in bodies[0]
    assert bodies[0]["max_completion_tokens"] > 0


def test_connection_test_falls_back_to_max_tokens_when_a_gateway_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, allow_private=False: url)
    refused = FakeResponse(
        400,
        {"error": {"message": "Unsupported parameter", "param": "max_completion_tokens", "code": "unsupported_parameter"}},
    )
    bodies = _record_posts(monkeypatch, [refused, FakeResponse(200, {"choices": []})])
    ok, _detail = settings_api._test_openai_connection("sk-test", "old-model", "http://gateway:4000/v1")
    assert ok
    assert len(bodies) == 2
    assert "max_completion_tokens" not in bodies[1] and bodies[1]["max_tokens"] > 0


def test_load_models_lists_what_the_key_can_use(monkeypatch: pytest.MonkeyPatch) -> None:
    """UAT 2026-11-29: a fixed list missed newer models and offered ones a key couldn't use."""
    listed = ["text-embedding-3-small", "whisper-1", "tts-1", "dall-e-3", "omni-moderation-latest",
              "gpt-4o-realtime-preview", "model-b", "gpt-4o-mini", "model-a"]
    monkeypatch.setattr(settings_api.requests, "get", lambda url, **_kw: FakeResponse(200, {"data": [{"id": m} for m in listed]}))
    assert settings_api._list_openai_models("sk-test") == ["gpt-4o-mini", "model-a", "model-b"]


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("", "The model some-model isn't available to this key (HTTP 404). Load models lists the ones it can use."),
        ("http://litellm:4000/v1", "litellm:4000 has no model some-model, or this isn't its OpenAI-compatible address"),
    ],
)
def test_a_404_says_the_model_isnt_available(monkeypatch: pytest.MonkeyPatch, base_url: str, expected: str) -> None:
    monkeypatch.setattr(settings_api.requests, "post", lambda url, **_kw: FakeResponse(404, {"error": {"message": "nope"}}))
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, allow_private=False: url)
    ok, detail = settings_api._test_openai_connection("sk-test", "some-model", base_url)
    assert not ok
    assert detail.startswith(expected)


def test_a_redirect_is_not_a_passing_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """R5: raise_for_status lets a 3xx through, so a redirecting gateway 'passed'."""
    monkeypatch.setattr(
        settings_api.requests, "post",
        lambda url, **_kw: FakeResponse(301, headers={"location": "https://gateway.example.com/v1/chat/completions"}),
    )
    monkeypatch.setattr(settings_api, "_validate_service_url", lambda url, allow_private=False: url)
    ok, detail = settings_api._test_openai_connection("sk-test", "m", "http://litellm:4000/v1")
    assert not ok
    assert detail == "This address redirects to https://gateway.example.com. Enter that address instead."
