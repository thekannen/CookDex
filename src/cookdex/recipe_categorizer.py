from __future__ import annotations

import argparse
import random
import re
import time
from typing import Callable

import requests

from .categorizer_core import MealieCategorizer, ProviderUnavailableError
from .config import (
    env_or_config,
    normalize_ollama_url,
    require_float,
    require_int,
    resolve_mealie_api_key,
    resolve_mealie_url,
    secret,
    to_bool,
)
from .url_security import validate_service_url


def require_str(value: object, field: str) -> str:
    if isinstance(value, str):
        return value
    raise ValueError(f"Invalid value for '{field}': expected string, got {type(value).__name__}")


DEFAULT_BATCH_SIZE = 50
OLLAMA_DEFAULT_BATCH_SIZE = 1
OLLAMA_DEFAULT_REQUEST_TIMEOUT = 300
OLLAMA_DEFAULT_NUM_CTX = 2048
OLLAMA_DEFAULT_NUM_PREDICT = 512
OLLAMA_DEFAULT_NUM_THREAD = 4

MAX_WORKERS: int = require_int(env_or_config("MAX_WORKERS", "categorizer.max_workers", 1, int), "categorizer.max_workers")
INTER_REQUEST_DELAY: float = require_float(
    env_or_config("INTER_REQUEST_DELAY", "categorizer.inter_request_delay", 3.0, float),
    "categorizer.inter_request_delay",
)
TAG_MAX_NAME_LENGTH: int = require_int(
    env_or_config("TAG_MAX_NAME_LENGTH", "categorizer.tag_max_name_length", 24, int),
    "categorizer.tag_max_name_length",
)
TAG_MIN_USAGE: int = require_int(env_or_config("TAG_MIN_USAGE", "categorizer.tag_min_usage", 0, int), "categorizer.tag_min_usage")


def parse_args(forced_provider: str | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Categorize Mealie recipes using configured provider.")
    if not forced_provider:
        parser.add_argument(
            "--provider",
            choices=["ollama", "chatgpt", "anthropic"],
            help="Override provider from .env/environment for this run.",
        )
    parser.add_argument("--recat", action="store_true", help="Re-categorize all recipes.")
    parser.add_argument("--missing-tags", action="store_true", help="Only process recipes missing tags.")
    parser.add_argument(
        "--missing-categories",
        action="store_true",
        help="Only process recipes missing categories.",
    )
    parser.add_argument("--missing-tools", action="store_true", help="Only process recipes missing tools.")
    parser.add_argument(
        "--max-recipes",
        type=int,
        default=None,
        metavar="N",
        help="Only send the first N qualifying recipes to the AI (try it out before a full run).",
    )
    return parser.parse_args()


def derive_target_mode(args: argparse.Namespace) -> str:
    selected = [
        bool(getattr(args, "missing_tags", False)),
        bool(getattr(args, "missing_categories", False)),
        bool(getattr(args, "missing_tools", False)),
    ]
    if sum(selected) > 1:
        return "missing-either"
    if getattr(args, "missing_tags", False):
        return "missing-tags"
    if getattr(args, "missing_categories", False):
        return "missing-categories"
    if getattr(args, "missing_tools", False):
        return "missing-tools"
    return "missing-either"


def resolve_provider(cli_provider: str | None = None, forced_provider: str | None = None) -> str:
    provider = forced_provider or cli_provider or env_or_config("CATEGORIZER_PROVIDER", "categorizer.provider", "chatgpt")
    provider = require_str(provider, "categorizer.provider").strip().lower()
    if provider not in {"ollama", "chatgpt", "anthropic"}:
        raise ValueError(
            "Invalid provider. Use 'ollama', 'chatgpt', or 'anthropic' via --provider "
            "or CATEGORIZER_PROVIDER in .env or the environment."
        )
    return provider


def cache_file_for_provider(provider: str) -> str:
    return require_str(
        env_or_config("CACHE_FILE", f"categorizer.cache_files.{provider}", f"cache/results_{provider}.json"),
        f"categorizer.cache_files.{provider}",
    )


def batch_size_for_provider(provider: str) -> int:
    if provider == "ollama":
        ollama_batch_size = env_or_config("OLLAMA_BATCH_SIZE", "providers.ollama.batch_size", None, int)
        if ollama_batch_size is not None:
            return require_int(ollama_batch_size, "providers.ollama.batch_size")
        return require_int(
            env_or_config("BATCH_SIZE", "categorizer.batch_size", OLLAMA_DEFAULT_BATCH_SIZE, int),
            "categorizer.batch_size",
        )
    return require_int(
        env_or_config("BATCH_SIZE", "categorizer.batch_size", DEFAULT_BATCH_SIZE, int),
        "categorizer.batch_size",
    )


_MAX_RATE_LIMIT_RETRIES = 5


def _http_error_detail(response) -> str:
    def normalize(value: object) -> str:
        return " ".join(str(value).split())[:300]

    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = None

    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if message:
                return normalize(message)
        if isinstance(error, str):
            return normalize(error)
        message = payload.get("message")
        if message:
            return normalize(message)

    text = (getattr(response, "text", "") or "").strip()
    return normalize(text)


def _raise_for_non_retryable_provider_error(provider: str, response, credential_name: str | None = None) -> None:
    status = response.status_code
    if 300 <= status < 400:
        # Redirects aren't followed, so the key isn't sent on to another host.
        raise ProviderUnavailableError(
            f"{provider}: the provider address answered with a redirect (HTTP {status}"
            f"{' to ' + response.headers.get('Location') if response.headers.get('Location') else ''}). "
            "Enter the final address in Settings."
        )
    if status == 429 or status < 400 or status >= 500:
        return

    detail = _http_error_detail(response)
    detail_suffix = f" Detail: {detail}" if detail else ""

    if status == 401:
        credential_hint = f" Check {credential_name}." if credential_name else " Check provider credentials."
        raise ProviderUnavailableError(
            f"{provider}: HTTP 401 Unauthorized from provider.{credential_hint}{detail_suffix}"
        )
    if status == 403:
        raise ProviderUnavailableError(
            f"{provider}: HTTP 403 Forbidden from provider. Check API key permissions, project access, "
            f"and model access.{detail_suffix}"
        )

    raise ProviderUnavailableError(
        f"{provider}: non-retryable HTTP {status} from provider. Check provider configuration.{detail_suffix}"
    )


def _rate_limit_wait(provider: str, response, rate_limit_hits: int) -> float:
    """Return seconds to sleep on a 429/5xx, using Retry-After when available."""
    retry_after = response.headers.get("Retry-After")
    if retry_after and retry_after.replace(".", "", 1).isdigit():
        wait = float(retry_after) + random.uniform(1.0, 3.0)
    else:
        # More aggressive backoff: start at 10s, grow slowly, cap at 90s
        wait = min(10.0 + 5.0 * rate_limit_hits, 90.0) + random.uniform(1.0, 3.0)
    print(
        f"[retry] {provider} HTTP {response.status_code} "
        f"(rate-limit hit #{rate_limit_hits + 1}), sleeping {wait:.1f}s",
        flush=True,
    )
    return wait


# Response formats to ask an OpenAI-compatible API for, in order. json_object
# works almost everywhere; some providers (Infomaniak, #199) dropped it for
# structured output; a few local servers take neither, and the prompt already
# asks for JSON alone.
_CHATGPT_FORMATS = ("json_object", "json_schema", "none")
# Which of those worked, per (base URL, model), so a run asks a provider that
# refused one only once.
_chatgpt_format_index: dict[tuple[str, str], int] = {}

_CATEGORIZE_RESULTS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string"},
                    "categories": {"type": "array", "items": {"type": "string"}},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "tools": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["slug", "categories", "tags", "tools"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


def _set_response_format(payload: dict, kind: str) -> None:
    if kind == "json_object":
        payload["response_format"] = {"type": "json_object"}
    elif kind == "json_schema":
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "recipe_suggestions", "strict": True, "schema": _CATEGORIZE_RESULTS_SCHEMA},
        }
    else:
        payload.pop("response_format", None)


# (base URL, model) pairs whose API refused "temperature" (OpenAI's reasoning
# models take only the default), so a run asks without it after the first refusal.
_chatgpt_no_temperature: set[tuple[str, str]] = set()


def _rejects_parameter(response, name: str) -> bool:
    """True when a 400 names *name* as the parameter it won't take."""
    if response.status_code != 400:
        return False
    return name in f"{_http_error_detail(response)} {getattr(response, 'text', '') or ''}".lower()


def _rejects_response_format(response) -> bool:
    """True when a 400/422 says the provider won't take the response_format asked for."""
    if response.status_code not in (400, 422):
        return False
    text = f"{_http_error_detail(response)} {getattr(response, 'text', '') or ''}".lower()
    return "response_format" in text or "json_object" in text or "json_schema" in text


def query_chatgpt(
    prompt_text: str,
    model: str,
    base_url: str,
    api_key: str,
    request_timeout: int,
    http_retries: int,
) -> str | None:
    key = (base_url.rstrip("/"), model)
    formats = _CHATGPT_FORMATS[_chatgpt_format_index.get(key, 0):]
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a precise JSON-only assistant."},
            {"role": "user", "content": prompt_text + "\n\nRespond only with valid JSON."},
        ],
    }
    _set_response_format(payload, formats[0])
    if key not in _chatgpt_no_temperature:
        payload["temperature"] = 0
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_error = None
    attempt = 0
    rate_limit_hits = 0

    while attempt < http_retries:
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=request_timeout, allow_redirects=False)
            if response.status_code == 429:
                if rate_limit_hits >= _MAX_RATE_LIMIT_RETRIES:
                    raise ProviderUnavailableError(
                        f"ChatGPT: {_MAX_RATE_LIMIT_RETRIES} consecutive rate-limit (429) retries exhausted — "
                        "API quota likely exceeded"
                    )
                time.sleep(_rate_limit_wait("ChatGPT", response, rate_limit_hits))
                rate_limit_hits += 1
                continue  # don't increment attempt for rate limits
            if 500 <= response.status_code < 600:
                wait_for = (1.5 * (2 ** attempt)) + random.uniform(0, 0.5)
                print(
                    f"[retry] ChatGPT HTTP {response.status_code} "
                    f"(attempt {attempt + 1}/{http_retries}), sleeping {wait_for:.1f}s"
                )
                time.sleep(wait_for)
                attempt += 1
                continue

            if "temperature" in payload and _rejects_parameter(response, "temperature"):
                print(f"[warn] ChatGPT: model {model!r} doesn't take a temperature; asking without one.", flush=True)
                _chatgpt_no_temperature.add(key)
                payload.pop("temperature")
                continue
            if len(formats) > 1 and _rejects_response_format(response):
                # Some OpenAI-compatible providers dropped json_object (or never
                # had structured output). Try the next format, and keep using
                # whichever one works for the rest of the run.
                print(
                    f"[warn] ChatGPT: the provider doesn't accept response format {formats[0]!r} "
                    f"({_http_error_detail(response)}); trying {formats[1]!r}.",
                    flush=True,
                )
                formats = formats[1:]
                _chatgpt_format_index[key] = len(_CHATGPT_FORMATS) - len(formats)
                _set_response_format(payload, formats[0])
                continue
            _raise_for_non_retryable_provider_error("ChatGPT", response, "OPENAI_API_KEY")
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            # A refusal or tool-call reply carries no text content.
            return content.strip() if isinstance(content, str) else None
        except requests.RequestException as exc:
            last_error = exc
            attempt += 1
            if attempt < http_retries:
                wait_for = (1.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.5)
                print(
                    f"[retry] ChatGPT request exception (attempt {attempt}/{http_retries}): {exc}. "
                    f"Sleeping {wait_for:.1f}s"
                )
                time.sleep(wait_for)
            continue
        except (ValueError, KeyError, TypeError) as exc:
            # The categorizer retries and falls back, so this isn't the run's outcome.
            print(f"[retry] ChatGPT response parse error: {exc}")
            return None

    print(f"ChatGPT request error: {last_error or 'exhausted retries'}")
    return None


OLLAMA_ARRAY_SCHEMA: dict = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "slug": {"type": "string"},
            "categories": {"type": "array", "items": {"type": "string"}},
            "tags": {"type": "array", "items": {"type": "string"}},
            "tools": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["slug", "categories", "tags", "tools"],
    },
}


_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _without_thinking(text: str) -> str:
    """Drop a reasoning model's <think> block, in case the server sends it inline."""
    return _THINK_BLOCK.sub("", text).strip()


def _raise_ollama_not_found(response, model: str, generate_url: str) -> None:
    """Say which of the two things a 404 from Ollama means."""
    detail = _http_error_detail(response)
    if "model" in detail.lower():
        raise ProviderUnavailableError(
            f"Ollama: model '{model}' isn't on the server. Pull it with `ollama pull {model}` "
            f"or pick a listed model in Settings. Detail: {detail}"
        )
    raise ProviderUnavailableError(
        f"Ollama: nothing answered at {generate_url} (HTTP 404). Check the Ollama address in Settings; "
        f"it should be the server address, like http://host.docker.internal:11434. Detail: {detail}"
    )


def query_ollama(
    prompt_text: str,
    model: str,
    url: str,
    request_timeout: int,
    http_retries: int,
    options: dict[str, int | float],
) -> str | None:
    payload = {
        "model": model,
        "prompt": prompt_text + "\n\nRespond only with valid JSON.",
        "format": OLLAMA_ARRAY_SCHEMA,
        "options": options,
        # Reasoning models (qwen3, deepseek-r1, ...) otherwise think out loud
        # before the JSON; it's slow, and older servers put it in the reply.
        "think": False,
    }
    generate_url = f"{normalize_ollama_url(url)}/generate"
    last_error = None
    attempt = 0
    rate_limit_hits = 0

    while attempt < http_retries:
        try:
            response = requests.post(
                generate_url,
                headers={"Content-Type": "application/json"},
                json={**payload, "stream": False},
                timeout=request_timeout,
                allow_redirects=False,
            )
            if response.status_code == 429:
                if rate_limit_hits >= _MAX_RATE_LIMIT_RETRIES:
                    raise ProviderUnavailableError(
                        f"Ollama: {_MAX_RATE_LIMIT_RETRIES} consecutive rate-limit (429) retries exhausted"
                    )
                time.sleep(_rate_limit_wait("Ollama", response, rate_limit_hits))
                rate_limit_hits += 1
                continue
            if 500 <= response.status_code < 600:
                wait_for = (1.25 * (2 ** attempt)) + random.uniform(0, 0.5)
                print(
                    f"[retry] Ollama HTTP {response.status_code} "
                    f"(attempt {attempt + 1}/{http_retries}), sleeping {wait_for:.1f}s"
                )
                time.sleep(wait_for)
                attempt += 1
                continue

            if response.status_code == 400 and "think" in payload and "think" in response.text.lower():
                # A server or model that doesn't know the option: ask without it.
                payload.pop("think")
                continue
            if response.status_code == 404:
                _raise_ollama_not_found(response, model, generate_url)
            _raise_for_non_retryable_provider_error("Ollama", response)
            response.raise_for_status()
            data = response.json()
            text = data.get("response") if isinstance(data, dict) else None
            return _without_thinking(text) if isinstance(text, str) else None
        except requests.RequestException as exc:
            last_error = exc
            attempt += 1
            if attempt < http_retries:
                wait_for = (1.25 * (2 ** (attempt - 1))) + random.uniform(0, 0.5)
                print(
                    f"[retry] Ollama request exception (attempt {attempt}/{http_retries}): {exc}. "
                    f"Sleeping {wait_for:.1f}s"
                )
                time.sleep(wait_for)
            continue

    print(f"Ollama request error: {last_error or 'exhausted retries'}")
    return None


def query_anthropic(
    prompt_text: str,
    model: str,
    base_url: str,
    api_key: str,
    request_timeout: int,
    http_retries: int,
    max_tokens: int,
) -> str | None:
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        # No assistant prefill: Claude 4.6 and later answer one with a 400.
        "messages": [{"role": "user", "content": prompt_text + "\n\nRespond only with valid JSON."}],
        "system": "You are a precise JSON-only assistant. Always respond with a raw JSON array.",
    }
    url = f"{base_url.rstrip('/')}/messages"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    last_error = None
    attempt = 0
    rate_limit_hits = 0

    while attempt < http_retries:
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=request_timeout, allow_redirects=False)
            if response.status_code == 429:
                if rate_limit_hits >= _MAX_RATE_LIMIT_RETRIES:
                    raise ProviderUnavailableError(
                        f"Anthropic: {_MAX_RATE_LIMIT_RETRIES} consecutive rate-limit (429) retries exhausted — "
                        "API quota likely exceeded"
                    )
                time.sleep(_rate_limit_wait("Anthropic", response, rate_limit_hits))
                rate_limit_hits += 1
                continue  # don't increment attempt for rate limits
            if 500 <= response.status_code < 600:
                wait_for = (1.5 * (2 ** attempt)) + random.uniform(0, 0.5)
                print(
                    f"[retry] Anthropic HTTP {response.status_code} "
                    f"(attempt {attempt + 1}/{http_retries}), sleeping {wait_for:.1f}s"
                )
                time.sleep(wait_for)
                attempt += 1
                continue

            _raise_for_non_retryable_provider_error("Anthropic", response, "ANTHROPIC_API_KEY")
            response.raise_for_status()
            data = response.json()
            content = data.get("content") if isinstance(data, dict) else None
            blocks = content if isinstance(content, list) else []
            text = next((b.get("text") for b in blocks if isinstance(b, dict) and b.get("type", "text") == "text"), None)
            if not isinstance(text, str) or not text.strip():
                return None
            return text.strip()
        except requests.RequestException as exc:
            last_error = exc
            attempt += 1
            if attempt < http_retries:
                wait_for = (1.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.5)
                print(
                    f"[retry] Anthropic request exception (attempt {attempt}/{http_retries}): {exc}. "
                    f"Sleeping {wait_for:.1f}s"
                )
                time.sleep(wait_for)
            continue
        except (ValueError, KeyError, TypeError) as exc:
            print(f"[retry] Anthropic response parse error: {exc}")
            return None

    print(f"Anthropic request error: {last_error or 'exhausted retries'}")
    return None


def _checked_url(url: str, setting: str) -> str:
    """The provider address, checked once when the job starts. LAN addresses
    are allowed: Ollama and AI gateways usually run there."""
    try:
        return validate_service_url(url, allow_private=True)
    except ValueError as exc:
        raise ValueError(f"{setting} can't be used: {exc}") from exc


def build_provider_query(provider: str) -> tuple[Callable[[str], str | None], str]:
    if provider == "anthropic":
        api_key = secret("ANTHROPIC_API_KEY", required=True)
        base_url = require_str(
            env_or_config("ANTHROPIC_BASE_URL", "providers.anthropic.base_url", "https://api.anthropic.com/v1"),
            "providers.anthropic.base_url",
        )
        base_url = _checked_url(base_url, "ANTHROPIC_BASE_URL")
        model = require_str(
            env_or_config("ANTHROPIC_MODEL", "providers.anthropic.model", ""),
            "providers.anthropic.model",
        ).strip()
        if not model:
            raise ValueError("providers.anthropic.model is required when provider is anthropic.")
        request_timeout = require_int(
            env_or_config("ANTHROPIC_REQUEST_TIMEOUT", "providers.anthropic.request_timeout", 120, int),
            "providers.anthropic.request_timeout",
        )
        http_retries = max(
            1,
            require_int(
                env_or_config("ANTHROPIC_HTTP_RETRIES", "providers.anthropic.http_retries", 3, int),
                "providers.anthropic.http_retries",
            ),
        )
        max_tokens = require_int(
            env_or_config("ANTHROPIC_MAX_TOKENS", "providers.anthropic.max_tokens", 8192, int),
            "providers.anthropic.max_tokens",
        )

        def _query_anthropic(prompt_text: str) -> str | None:
            return query_anthropic(prompt_text, model, base_url, api_key, request_timeout, http_retries, max_tokens)

        return _query_anthropic, f"Anthropic ({model})"

    if provider == "chatgpt":
        api_key = secret("OPENAI_API_KEY", required=True)
        base_url = require_str(
            env_or_config("OPENAI_BASE_URL", "providers.chatgpt.base_url", "https://api.openai.com/v1"),
            "providers.chatgpt.base_url",
        )
        base_url = _checked_url(base_url, "OPENAI_BASE_URL")
        model = require_str(
            env_or_config("OPENAI_MODEL", "providers.chatgpt.model", "gpt-4o-mini"),
            "providers.chatgpt.model",
        )
        request_timeout = require_int(
            env_or_config("OPENAI_REQUEST_TIMEOUT", "providers.chatgpt.request_timeout", 120, int),
            "providers.chatgpt.request_timeout",
        )
        http_retries = max(
            1,
            require_int(
                env_or_config("OPENAI_HTTP_RETRIES", "providers.chatgpt.http_retries", 3, int),
                "providers.chatgpt.http_retries",
            ),
        )

        def _query_chatgpt(prompt_text: str) -> str | None:
            return query_chatgpt(prompt_text, model, base_url, api_key, request_timeout, http_retries)

        return _query_chatgpt, f"ChatGPT ({model})"

    model = require_str(
        env_or_config("OLLAMA_MODEL", "providers.ollama.model", ""),
        "providers.ollama.model",
    )
    if not model:
        raise ValueError(
            "No Ollama model configured. Set OLLAMA_MODEL in environment, "
            "config file, or the Settings UI."
        )
    url = require_str(
        env_or_config("OLLAMA_URL", "providers.ollama.url", "http://localhost:11434/api"),
        "providers.ollama.url",
    )
    url = _checked_url(normalize_ollama_url(url), "OLLAMA_URL")
    request_timeout = require_int(
        env_or_config("OLLAMA_REQUEST_TIMEOUT", "providers.ollama.request_timeout", OLLAMA_DEFAULT_REQUEST_TIMEOUT, int),
        "providers.ollama.request_timeout",
    )
    http_retries = max(
        1,
        require_int(
            env_or_config("OLLAMA_HTTP_RETRIES", "providers.ollama.http_retries", 3, int),
            "providers.ollama.http_retries",
        ),
    )
    options = {
        "num_ctx": require_int(
            env_or_config("OLLAMA_NUM_CTX", "providers.ollama.options.num_ctx", OLLAMA_DEFAULT_NUM_CTX, int),
            "providers.ollama.options.num_ctx",
        ),
        "temperature": require_float(
            env_or_config("OLLAMA_TEMPERATURE", "providers.ollama.options.temperature", 0.0, float),
            "providers.ollama.options.temperature",
        ),
        "num_predict": require_int(
            env_or_config("OLLAMA_NUM_PREDICT", "providers.ollama.options.num_predict", OLLAMA_DEFAULT_NUM_PREDICT, int),
            "providers.ollama.options.num_predict",
        ),
        "top_p": require_float(
            env_or_config("OLLAMA_TOP_P", "providers.ollama.options.top_p", 0.8, float),
            "providers.ollama.options.top_p",
        ),
        "num_thread": require_int(
            env_or_config("OLLAMA_NUM_THREAD", "providers.ollama.options.num_thread", OLLAMA_DEFAULT_NUM_THREAD, int),
            "providers.ollama.options.num_thread",
        ),
    }

    def _query_ollama(prompt_text: str) -> str | None:
        return query_ollama(prompt_text, model, url, request_timeout, http_retries, options)

    return _query_ollama, f"Ollama ({model})"


def main(forced_provider: str | None = None) -> None:
    args = parse_args(forced_provider=forced_provider)

    dry_run = bool(env_or_config("DRY_RUN", "runtime.dry_run", False, to_bool))
    mealie_url = resolve_mealie_url()
    mealie_api_key = resolve_mealie_api_key(required=True)

    provider = resolve_provider(getattr(args, "provider", None), forced_provider=forced_provider)
    query_text, provider_name = build_provider_query(provider)

    categorizer = MealieCategorizer(
        mealie_url=mealie_url,
        mealie_api_key=mealie_api_key,
        batch_size=batch_size_for_provider(provider),
        max_workers=MAX_WORKERS,
        replace_existing=args.recat,
        cache_file=cache_file_for_provider(provider),
        query_text=query_text,
        provider_name=provider_name,
        target_mode=derive_target_mode(args),
        tag_max_name_length=TAG_MAX_NAME_LENGTH,
        tag_min_usage=TAG_MIN_USAGE,
        dry_run=dry_run,
        inter_request_delay=INTER_REQUEST_DELAY,
        max_recipes=args.max_recipes,
    )
    categorizer.run()


if __name__ == "__main__":
    main()
