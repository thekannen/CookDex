"""AI provider calls: rejected temperature, no assistant prefill, checked
addresses and no followed redirects."""
import pytest

from cookdex import recipe_categorizer
from cookdex.categorizer_core import ProviderUnavailableError, parse_json_response


class _Response:
    def __init__(self, status_code, body=None, text="", headers=None):
        self.status_code = status_code
        self._body = body
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(response=self)


_CHAT_OK = {"choices": [{"message": {"content": '[{"slug": "a"}]'}}]}
_TEMPERATURE_400 = {
    "error": {
        "message": "Unsupported value: 'temperature' does not support 0 with this model. Only the default (1) value is supported.",
        "param": "temperature",
    }
}


@pytest.fixture(autouse=True)
def _fresh_provider_memory(monkeypatch):
    monkeypatch.setattr(recipe_categorizer, "_chatgpt_format_index", {})
    monkeypatch.setattr(recipe_categorizer, "_chatgpt_no_temperature", set(), raising=False)


def _record(monkeypatch, replies):
    sent = []

    def post(url, headers=None, json=None, timeout=None, **kwargs):
        sent.append({"url": url, "json": dict(json), **kwargs})
        return replies.pop(0)

    monkeypatch.setattr("cookdex.recipe_categorizer.requests.post", post)
    return sent


def test_chatgpt_asks_again_without_temperature_when_the_model_refuses_it(monkeypatch):
    sent = _record(monkeypatch, [_Response(400, _TEMPERATURE_400), _Response(200, _CHAT_OK), _Response(200, _CHAT_OK)])
    args = ("o4-mini", "https://api.openai.com/v1", "key", 5, 3)
    assert recipe_categorizer.query_chatgpt("p", *args) == '[{"slug": "a"}]'
    assert sent[0]["json"]["temperature"] == 0
    assert "temperature" not in sent[1]["json"]
    # The rest of the run asks without it straight away.
    recipe_categorizer.query_chatgpt("p", *args)
    assert len(sent) == 3 and "temperature" not in sent[2]["json"]


def test_anthropic_sends_no_assistant_prefill(monkeypatch):
    body = {"content": [{"type": "text", "text": '```json\n[{"slug": "a", "tags": []}]\n```'}]}
    sent = _record(monkeypatch, [_Response(200, body)])
    answer = recipe_categorizer.query_anthropic("p", "claude-opus-5-5", "https://api.anthropic.com/v1", "key", 5, 3, 100)
    assert [m["role"] for m in sent[0]["json"]["messages"]] == ["user"]
    assert parse_json_response(answer) == [{"slug": "a", "tags": []}]


@pytest.mark.parametrize(
    "call",
    [
        lambda: recipe_categorizer.query_chatgpt("p", "m", "https://gw.test/v1", "key", 5, 3),
        lambda: recipe_categorizer.query_anthropic("p", "m", "https://gw.test/v1", "key", 5, 3, 100),
        lambda: recipe_categorizer.query_ollama("p", "m", "http://ollama.test:11434", 5, 3, {}),
    ],
)
def test_provider_calls_do_not_follow_redirects(monkeypatch, call):
    sent = _record(monkeypatch, [_Response(302, headers={"Location": "http://elsewhere.test/"})])
    with pytest.raises(ProviderUnavailableError, match="redirect"):
        call()
    assert sent[0]["allow_redirects"] is False


@pytest.mark.parametrize(
    ("provider", "env"),
    [
        ("chatgpt", {"OPENAI_API_KEY": "k", "OPENAI_BASE_URL": "http://169.254.169.254/v1"}),
        ("anthropic", {"ANTHROPIC_API_KEY": "k", "ANTHROPIC_MODEL": "m", "ANTHROPIC_BASE_URL": "file:///etc/passwd"}),
        ("ollama", {"OLLAMA_MODEL": "m", "OLLAMA_URL": "http://169.254.169.254:11434"}),
    ],
)
def test_provider_address_is_checked_when_the_job_starts(monkeypatch, provider, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="can't be used"):
        recipe_categorizer.build_provider_query(provider)


def test_lan_address_is_allowed(monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "m")
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    _query, name = recipe_categorizer.build_provider_query("ollama")
    assert name == "Ollama (m)"


def _bare_categorizer(query_text):
    from cookdex.categorizer_core import MealieCategorizer

    categorizer = MealieCategorizer.__new__(MealieCategorizer)
    categorizer.query_text = query_text
    categorizer.query_retries = 3
    categorizer.query_retry_base_seconds = 0
    categorizer._throttle = lambda: None
    categorizer.log = lambda message: None
    categorizer.increment_stat = lambda name, amount=1: None
    return categorizer


def test_a_provider_that_keeps_failing_is_asked_three_times_per_batch_not_nine(monkeypatch):
    monkeypatch.setattr("cookdex.recipe_categorizer.time.sleep", lambda _s: None)
    sent = _record(monkeypatch, [_Response(503) for _ in range(9)])
    categorizer = _bare_categorizer(
        lambda prompt: recipe_categorizer.query_chatgpt(prompt, "m", "https://api.openai.com/v1", "key", 5, 3)
    )
    assert categorizer.safe_query_with_retry("prompt") is None
    assert len(sent) == 3


def test_a_reply_that_is_not_json_is_still_asked_again(monkeypatch):
    replies = ["not json", "still not", '[{"slug": "a"}]']
    categorizer = _bare_categorizer(lambda prompt: replies.pop(0))
    assert categorizer.safe_query_with_retry("prompt") == [{"slug": "a"}]
    assert replies == []
