from __future__ import annotations

import math
import os
import sqlite3
from contextlib import suppress
from threading import Lock
from typing import Any, NamedTuple
from urllib.parse import urljoin, urlsplit

import requests
from fastapi import APIRouter, Depends, HTTPException

from ...api_client import MealieApiClient
from ...config import normalize_mealie_url, normalize_ollama_url, with_retired_mealie_hint
from ...db_client import (
    HostKeyChangedError,
    build_db_url,
    connection_failure_reason,
    describe_connection_error,
    is_db_enabled,
    last_db_problem,
    legacy_db_fields,
    parse_db_url,
    record_db_problem,
)
from ...deleted_recipes import MAX_KEEP_DAYS
from ...mealie_backup import MAX_BACKUP_TIMEOUT_MINUTES
from ...mealie_slots import MAX_LIMIT as MAX_PARALLEL_REQUESTS
from ...providers.mealie import untested_version_note
from ...url_security import check_url_shape, request_with_url_validation, validate_service_url
from ..db_detect import (
    _detect_db_credentials,
    _parse_mealie_env,  # noqa: F401  -- re-exported for tests
)
from ..deps import (
    KEY_ADDRESS,
    Services,
    build_runtime_env,
    env_payload,
    is_catalog_env_key,
    key_follows_address,
    require_editor_session,
    require_owner_session,
    resolve_runtime_value,
    require_services,
    stored_key_for,
)
from ..env_catalog import ENV_SPEC_BY_KEY, MAX_RUN_DURATION_SECONDS_CAP, EnvVarSpec
from ..schemas import (
    DbDetectRequest,
    DbTestRequest,
    DredgerSiteCreateRequest,
    DredgerSitesValidateRequest,
    MealieSignInRequest,
    ProviderConnectionTestRequest,
    SettingsUpdateRequest,
)
from ..settings_migration import MIGRATION_DOC, RETIRED_MEALIE_DOC, retired_mealie_hint

router = APIRouter(tags=["settings"])


def _validate_service_url(url: str, *, allow_private: bool = False) -> str:
    """Validate that a URL is safe for server-side requests (SSRF protection).

    Checks scheme, resolves DNS, and blocks private/link-local/loopback IPs
    unless *allow_private* is True (e.g. for user-configured Mealie/Ollama on LAN).
    """
    return validate_service_url(url, allow_private=allow_private)


def _safe_request_error(exc: requests.RequestException) -> str:
    """Return a user-friendly error without leaking stack traces."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return f"Request failed with HTTP {status}."
    return f"Connection failed: {type(exc).__name__}."


def _in_container() -> bool:
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


def _unreachable_message(base_url: str, exc: requests.RequestException) -> str:
    """Say which address was tried and the likely fix, without internals."""
    if isinstance(exc.__cause__, requests.RequestException):
        exc = exc.__cause__  # MealieApiClient wraps the real one
    parts = urlsplit(base_url)
    where = parts.netloc or base_url
    if isinstance(exc, requests.exceptions.SSLError):
        return f"{where} answered, but its HTTPS certificate wasn't accepted. If Mealie uses plain http, change the address to http://."
    if isinstance(exc, requests.exceptions.Timeout):
        return f"{where} didn't answer within 12 seconds. Check the address, and that Mealie is running."
    message = f"Couldn't reach Mealie at {where}. Check the address and port, and that Mealie is running."
    if (parts.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"} and _in_container():
        message += (
            " CookDex runs in a container, where localhost means CookDex itself. Use your server's address,"
            " or Mealie's container name if they share a Docker network (like http://mealie:9000)."
        )
    return message


def _redirect_target(response: requests.Response, base_url: str) -> str:
    """Where a redirect points, as scheme and host only (no path or query)."""
    location = urlsplit(urljoin(base_url, response.headers.get("location") or ""))
    return f"{location.scheme}://{location.netloc}" if location.netloc else "another address"


def _redirect_message(response: requests.Response, base_url: str) -> str:
    return f"This address redirects to {_redirect_target(response, base_url)}. Enter that address instead."


_NOT_MEALIE = "No Mealie API at this address. Check the host and port you use to open Mealie."


def _checking_client(base_url: str, api_key: str = "") -> MealieApiClient:
    """A client for someone waiting on the answer: one attempt, since a retry only delays it.

    Redirects aren't followed, so a token or password only goes to the address
    checked. Jobs need the real address anyway: a redirected POST turns into a GET.
    """
    return MealieApiClient(base_url=base_url, api_key=api_key, retries=0, follow_redirects=False)


def _test_mealie_connection(url: str, api_key: str) -> tuple[bool, str, dict[str, Any]]:
    """Test Mealie connection and return (ok, message, capabilities)."""
    base_url = _validate_service_url(normalize_mealie_url(url), allow_private=True)
    client = _checking_client(base_url, api_key)
    capabilities: dict[str, Any] = {}
    try:
        response = client.request("GET", "/users/self", timeout=12)
    except requests.RequestException as exc:
        return False, _unreachable_message(base_url, exc), capabilities
    if 300 <= response.status_code < 400:
        return False, _redirect_message(response, base_url), capabilities
    if response.status_code in (401, 403):
        return False, "Mealie rejected the API token. Create a new one in Mealie (your profile, then API Tokens) and paste it here.", capabilities
    if response.status_code == 404:
        return False, _NOT_MEALIE, capabilities
    if response.status_code >= 400:
        return False, f"Mealie answered with HTTP {response.status_code}.", capabilities
    # Mealie's web frontend answers unknown paths with 200 and an HTML page, so a
    # 2xx alone doesn't prove this is the API. Require the user object.
    try:
        user = response.json()
    except ValueError:
        user = None
    if not isinstance(user, dict) or not (user.get("id") or user.get("username")):
        return False, "That address answered, but it isn't the Mealie API. Check the host and port you use to open Mealie.", capabilities
    capabilities["username"] = str(user.get("username") or user.get("email") or "")
    capabilities["account_note"] = _account_note(user)

    # Probe /about for server capabilities (version, features).
    for about_path in ("/about", "/admin/about"):
        try:
            about_resp = client.request("GET", about_path, timeout=8)
            if about_resp.status_code < 400:
                about = about_resp.json()
                if isinstance(about, dict):
                    capabilities["version"] = about.get("version") or about.get("versionLatest") or ""
                    capabilities["enableOpenaiTranscription"] = bool(about.get("enableOpenaiTranscriptionServices", False) or about.get("enable_openai_transcription_services", False))
                    break
        except Exception:
            pass

    who = f" as {capabilities['username']}" if capabilities.get("username") else ""
    detail = f"Connected to Mealie{who}."
    if capabilities.get("version"):
        detail = f"Connected to Mealie {capabilities['version']}{who}."
        note = untested_version_note(str(capabilities["version"]))
        if note:
            detail = f"{detail} {note}"
    return True, detail, capabilities


OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"


def _openai_base_url(url: str) -> str:
    """The OpenAI-compatible base address to call; empty means OpenAI itself."""
    base_url = (url or "").strip().rstrip("/")
    if not base_url:
        return OPENAI_DEFAULT_BASE_URL
    # Gateways like LiteLLM or LM Studio usually run on the LAN.
    return _validate_service_url(base_url, allow_private=True).rstrip("/")


def _rejected_param(response: requests.Response) -> str:
    """The parameter an OpenAI-style 400 says isn't supported, or ''."""
    if response.status_code != 400:
        return ""
    try:
        error = response.json().get("error") or {}
        return str(error.get("param") or "") if isinstance(error, dict) else ""
    except (ValueError, AttributeError):
        return ""


def _test_openai_connection(api_key: str, model: str, base_url: str = "") -> tuple[bool, str]:
    if not api_key:
        return False, "An API key is required."
    try:
        base_url = _openai_base_url(base_url)
    except ValueError:
        return False, "The service address is invalid or not allowed. Use the service's OpenAI-compatible http(s) base address."
    if base_url != OPENAI_DEFAULT_BASE_URL and not model:
        # The OpenAI default model doesn't exist on other services.
        return False, "Choose a model first. Load models lists the ones this service offers."
    endpoint = f"{base_url}/chat/completions"
    # OpenAI deprecated max_tokens, and its reasoning models reject it. Some
    # gateways only know max_tokens, so fall back to it once if refused.
    # A few tokens of room: reasoning models spend some before answering.
    body: dict[str, Any] = {
        "model": model or OPENAI_DEFAULT_MODEL,
        "messages": [{"role": "user", "content": "ping"}],
        "max_completion_tokens": 16,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        # URL validated by _openai_base_url above (scheme + metadata block).
        # Redirects aren't followed: only the address checked above is contacted.
        for _attempt in range(2):
            response = requests.post(endpoint, headers=headers, json=body, timeout=15, allow_redirects=False)  # nosec B113
            if _rejected_param(response) != "max_completion_tokens":
                break
            body["max_tokens"] = body.pop("max_completion_tokens")
        if 300 <= response.status_code < 400:
            # Not followed (the key only goes to the checked address), and
            # raise_for_status lets a 3xx through, so it isn't a pass.
            where = _redirect_target(response, base_url)
            return False, f"This address redirects to {where}. Enter that address instead."
        response.raise_for_status()
        if base_url != OPENAI_DEFAULT_BASE_URL:
            return True, f"{urlsplit(base_url).netloc} answered with model {body['model']}."
        return True, "OpenAI API key validated."
    except requests.RequestException as exc:
        if getattr(getattr(exc, "response", None), "status_code", None) == 404:
            if base_url == OPENAI_DEFAULT_BASE_URL:
                return False, (
                    f"The model {body['model']} isn't available to this key (HTTP 404). "
                    "Load models lists the ones it can use."
                )
            return False, (
                f"{urlsplit(base_url).netloc} has no model {body['model']}, or this isn't its "
                "OpenAI-compatible address (HTTP 404). Load models lists what it offers."
            )
        return False, _safe_request_error(exc)


def _test_anthropic_connection(api_key: str, model: str) -> tuple[bool, str]:
    if not api_key:
        return False, "Anthropic API key is required."
    if not model:
        return False, "Anthropic model is required."
    endpoint = "https://api.anthropic.com/v1/messages"
    body = {
        "model": model,
        "max_tokens": 1,
        "messages": [{"role": "user", "content": "ping"}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(endpoint, headers=headers, json=body, timeout=15, allow_redirects=False)
        response.raise_for_status()
        return True, "Anthropic API key validated."
    except requests.RequestException as exc:
        return False, _safe_request_error(exc)


def _ollama_models(base_url: str) -> list[dict[str, Any]] | None:
    """The models Ollama lists at ``/tags``, or None when it doesn't send a list.

    Callers validate *base_url* with ``_validate_service_url`` first (scheme and
    metadata-address block); redirects aren't followed, so nothing else is
    contacted. Raises ``requests.RequestException`` or ``ValueError`` like
    ``requests`` does.
    """
    # The same API base the jobs post to, so a passing test means jobs reach it too.
    tags_url = f"{normalize_ollama_url(base_url)}/tags"
    response = requests.get(tags_url, timeout=12, allow_redirects=False)  # nosec B113
    response.raise_for_status()
    payload = response.json()
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return None
    return [item for item in models if isinstance(item, dict)]


def _test_ollama_connection(url: str, model: str) -> tuple[bool, str]:
    try:
        base_url = _validate_service_url(url.strip().rstrip("/"), allow_private=True)
    except ValueError:
        return False, "Ollama URL is invalid or unreachable."
    if not base_url:
        return False, "Ollama URL is required."

    try:
        models = _ollama_models(base_url)
        if models is not None and model:
            found = any(str(item.get("name") or "").startswith(model) for item in models)
            if not found:
                return True, f"Connection OK, model '{model}' was not listed by Ollama."
        return True, "Ollama connection validated."
    except ValueError:
        return False, "Invalid response from Ollama server."
    except requests.RequestException as exc:
        return False, _safe_request_error(exc)


@router.get("/settings")
def get_settings(
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    secret_keys = sorted(services.state.list_encrypted_secrets().keys())
    return {
        "settings": services.state.list_settings(),
        "secrets": {key: "********" for key in secret_keys},
        "env": env_payload(services.state, services.cipher),
        # What the one-time move out of the container environment copied.
        "moved_from_environment": services.state.get_document(MIGRATION_DOC),
        # What the later one-time step saved from MEALIE_BASE_URL / MEALIE_API_TOKEN.
        "renamed_from_environment": services.state.get_document(RETIRED_MEALIE_DOC),
        # Why a job last couldn't use the database, while it's still set up.
        "db_problem": last_db_problem() if is_db_enabled(build_runtime_env(services.state, services.cipher)) else None,
    }


def _payload_has_secret_values(payload: SettingsUpdateRequest) -> bool:
    """Return True if the payload contains any non-empty secret values to encrypt."""
    for value in payload.secrets.values():
        if value is not None and str(value) != "":
            return True
    for key, value in payload.env.items():
        if value is None or str(value).strip() == "":
            continue
        spec = ENV_SPEC_BY_KEY.get(key.strip().upper())
        if spec is not None and spec.secret:
            return True
    return False


def _require_catalog_spec(key_name: str) -> EnvVarSpec:
    """Return the catalog spec for *key_name* or reject the request.

    Settings and secrets are exported into task subprocess environments, so
    an unknown key would let a caller define PATH, PYTHONPATH, LD_PRELOAD or
    similar and take control of the next task run.
    """
    if not is_catalog_env_key(key_name):
        raise HTTPException(status_code=422, detail=f"Unsupported environment key: {key_name}")
    return ENV_SPEC_BY_KEY[key_name]


class _Range(NamedTuple):
    smallest: float
    largest: float | None = None
    whole: bool = True
    # A value below the range that still means something, and what.
    special: tuple[int, str] | None = None


# Number settings and the range a save accepts. Jobs read stored values
# leniently (out-of-range values are clamped, unreadable ones fall back to
# the default), so only new saves are checked and nothing already stored
# needs migrating.
_NUMBER_RANGES: dict[str, _Range] = {
    "MAX_RUN_DURATION_SECONDS": _Range(1, MAX_RUN_DURATION_SECONDS_CAP),
    "MEALIE_MAX_PARALLEL_REQUESTS": _Range(1, MAX_PARALLEL_REQUESTS),
    "DELETED_RECIPES_KEEP_DAYS": _Range(1, MAX_KEEP_DAYS),
    "MEALIE_BACKUP_TIMEOUT_MINUTES": _Range(1, MAX_BACKUP_TIMEOUT_MINUTES),
    "OLLAMA_NUM_CTX": _Range(1),
    "OLLAMA_NUM_PREDICT": _Range(1, special=(-1, "no limit")),
    "OLLAMA_BATCH_SIZE": _Range(1),
    "OLLAMA_NUM_THREAD": _Range(1, special=(0, "Ollama decides")),
    "OLLAMA_REQUEST_TIMEOUT": _Range(1),
    "AI_BATCH_HEARTBEAT_SECONDS": _Range(0),
    "DREDGER_CACHE_EXPIRY_DAYS": _Range(0),
    "DREDGER_CRAWL_DELAY": _Range(0, whole=False),
}
# Other address settings: stored as entered, checked for their shape.
_URL_KEYS = {"OLLAMA_URL", "OPENAI_BASE_URL"}


def _check_url(key_name: str, url: str) -> None:
    try:
        check_url_shape(url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"{_label(key_name)}: {exc}") from exc


def _label(key_name: str) -> str:
    spec = ENV_SPEC_BY_KEY.get(key_name)
    return f"{spec.label} ({key_name})" if spec else key_name


def _number_value(key_name: str, value: str) -> str:
    smallest, largest, whole, special = _NUMBER_RANGES[key_name]
    kind = "a whole number" if whole else "a number"
    bounds = f"from {smallest:g} to {largest:g}" if largest is not None else f"of {smallest:g} or more"
    if special:
        bounds += f", or {special[0]} ({special[1]})"
    message = f"{_label(key_name)} must be {kind} {bounds}."
    try:
        number = int(value) if whole else float(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=message) from exc
    if special and number == special[0]:
        return str(number)
    # isfinite also refuses NaN, inf and 1e999 (which float() reads as inf).
    if not math.isfinite(number) or number < smallest or (largest is not None and number > largest):
        raise HTTPException(status_code=422, detail=message)
    return str(number) if whole else value


def _validate_env_value(key_name: str, value: str) -> str:
    """Check a value a save sends and return what to store.

    Every value is trimmed: a key pasted with a trailing space or newline
    would otherwise test fine in the page and be saved broken.
    """
    value = value.strip()
    spec = ENV_SPEC_BY_KEY.get(key_name)
    if key_name == "MEALIE_DB_URL":
        try:
            parse_db_url(value)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return value
    if key_name == "MEALIE_URL":
        normalized = normalize_mealie_url(value)
        _check_url(key_name, normalized)
        return normalized
    if key_name in _URL_KEYS:
        _check_url(key_name, value)
        return value
    if key_name in _NUMBER_RANGES:
        return _number_value(key_name, value)
    if spec is not None and spec.choices:
        lowered = value.lower()
        if lowered not in spec.choices:
            raise HTTPException(
                status_code=422,
                detail=f"{_label(key_name)} must be one of: {', '.join(c for c in spec.choices if c)}.",
            )
        return lowered
    return value


_DB_URL_KEY = "MEALIE_DB_URL"
_SSH_HOST_KEY = "MEALIE_DB_SSH_HOST"
# Saving a new SSH host forgets the stored URL; testing through another host
# or user leaves it out.
_SSH_ENDPOINT_KEYS = (_SSH_HOST_KEY, "MEALIE_DB_SSH_USER")


_WEAK_KEY_DETAIL = "MO_WEBUI_MASTER_KEY is set to a weak default. Set a strong key and restart."


@router.put("/settings")
def put_settings(
    payload: SettingsUpdateRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    if services.settings.weak_master_key and _payload_has_secret_values(payload):
        raise HTTPException(status_code=400, detail=f"Cannot store secrets: {_WEAK_KEY_DETAIL}")

    supplied_keys = {
        key.strip().upper()
        for source in (payload.env, payload.secrets)
        for key, value in source.items()
        if value is not None and str(value).strip()
    }

    # Stored settings and secrets are exported into task subprocess
    # environments by build_runtime_env, so every key has to be a known
    # catalog variable — otherwise a caller could define PATH or PYTHONPATH
    # and take over the next task run.
    # Every key is checked before anything is written, so a save that fails
    # on one field changes nothing (an address saved without the step below
    # that forgets its old key would send that key to the new address).
    # Each change is (is_secret, key, value); a value of None deletes.
    changes: list[tuple[bool, str, str | None]] = []
    for key, value in payload.settings.items():
        key_name = key.strip().upper()
        spec = _require_catalog_spec(key_name)
        if spec.secret:
            raise HTTPException(
                status_code=422,
                detail=f"{key_name} is a secret; send it under 'env' or 'secrets' so it is encrypted at rest.",
            )
        # Nothing, as under 'env' below, goes back to the default.
        text = "" if value is None else str(value).strip()
        changes.append((False, key_name, _validate_env_value(key_name, text) if text else None))

    for key, value in payload.secrets.items():
        key_name = key.strip().upper()
        if not key_name:
            continue
        spec = _require_catalog_spec(key_name)
        if not spec.secret:
            raise HTTPException(
                status_code=422,
                detail=f"{key_name} is not a secret; send it under 'env' or 'settings'.",
            )
        text = "" if value is None else str(value).strip()
        changes.append((True, key_name, _validate_env_value(key_name, text) if text else None))

    for key, value in payload.env.items():
        key_name = key.strip().upper()
        if not key_name:
            continue
        spec = _require_catalog_spec(key_name)
        if value is None or str(value).strip() == "":
            changes.append((spec.secret, key_name, None))
        else:
            changes.append((spec.secret, key_name, _validate_env_value(key_name, str(value))))

    if any(key_name.startswith(("MEALIE_DB_", "MEALIE_PG_")) for _secret, key_name, _value in changes):
        # A new database setting gets its own chance; the old reason no longer applies.
        record_db_problem("")

    # Together, so a key is never saved without its address, or the other way round.
    with services.state.transaction():
        addresses_before = _key_addresses(services)
        plain_settings: dict[str, str] = {}
        for is_secret, key_name, value_text in changes:
            if value_text is None:
                plain_settings.pop(key_name, None)
                (services.state.delete_secret if is_secret else services.state.delete_setting)(key_name)
            elif is_secret:
                services.state.set_secret(key_name, services.cipher.encrypt(value_text))
            else:
                plain_settings[key_name] = value_text
        if plain_settings:  # one write for all plain settings
            services.state.set_settings(plain_settings)

        # A saved key stays with the address it was saved for. When the address
        # changes and no new key came with it, forget the old key rather than
        # send it to the new address.
        addresses_after = _key_addresses(services)
        stored = services.state.list_encrypted_secrets()
        cleared: list[str] = []
        for key, address_key in KEY_ADDRESS.items():
            if key in supplied_keys or key not in stored:
                continue
            if not key_follows_address(address_key, addresses_before[address_key], addresses_after[address_key]):
                services.state.delete_secret(key)
                cleared.append(key)
        # The database URL holds its password and belongs to the SSH host it
        # was saved with, the same way.
        if (
            _DB_URL_KEY not in supplied_keys
            and _DB_URL_KEY in stored
            and _ssh_endpoint_changed(addresses_before, addresses_after, (_SSH_HOST_KEY,))
        ):
            services.state.delete_secret(_DB_URL_KEY)
            cleared.append(_DB_URL_KEY)

    result = get_settings(_session, services)
    result["cleared_secrets"] = cleared
    return result


def _key_addresses(services: Services) -> dict[str, str]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    return {key: runtime_env.get(key, "") for key in (*KEY_ADDRESS.values(), *_SSH_ENDPOINT_KEYS)}


def _ssh_endpoint_changed(before: dict[str, str], after: dict[str, str], keys: tuple[str, ...]) -> bool:
    """Whether a saved SSH host (or user) was changed to a different one.

    The same rule as for other keys: a URL saved before any SSH host was set
    may go to the first one entered.
    """
    return any(not key_follows_address(key, before.get(key), after.get(key)) for key in keys)


# Load models lists what OpenAI says the key can use, rather than a list
# kept here that goes stale as models come and go. Only kinds that can't
# answer a chat request are left out; the default model goes first.
_OPENAI_NOT_CHAT = ("embedding", "moderation", "whisper", "tts", "transcribe", "dall-e", "image", "audio", "realtime")


def _openai_chat_models(available: set[str]) -> list[str]:
    chat = (m for m in available if m and not any(word in m.lower() for word in _OPENAI_NOT_CHAT))
    return sorted(chat, key=lambda m: (m != OPENAI_DEFAULT_MODEL, m))

def _list_openai_models(api_key: str, base_url: str = "") -> list[str]:
    if not api_key:
        return []
    try:
        base_url = _openai_base_url(base_url)
    except ValueError:
        return []
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        # URL validated by _openai_base_url above (scheme + metadata block).
        response = requests.get(f"{base_url}/models", headers=headers, timeout=12, allow_redirects=False)  # nosec B113
        response.raise_for_status()
        data = response.json()
        available = {str(m.get("id", "")) for m in (data.get("data") or []) if isinstance(m, dict)}
        if base_url != OPENAI_DEFAULT_BASE_URL:
            # A gateway's model names are its own; list them all.
            return sorted(m for m in available if m)
        return _openai_chat_models(available)
    except (requests.RequestException, ValueError, AttributeError):
        return []


def _list_ollama_models(url: str) -> list[str]:
    base_url = (url or "").strip().rstrip("/")
    if not base_url:
        return []
    try:
        _validate_service_url(base_url, allow_private=True)
    except ValueError:
        return []
    try:
        models = _ollama_models(base_url) or []
    except (requests.RequestException, ValueError):
        return []
    return sorted(str(m["name"]) for m in models if m.get("name"))


def _list_anthropic_models(api_key: str) -> list[str]:
    if not api_key:
        return []
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    try:
        response = requests.get("https://api.anthropic.com/v1/models", headers=headers, timeout=12, allow_redirects=False)
        response.raise_for_status()
        data = response.json()
        return sorted(
            str(m.get("id", ""))
            for m in (data.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        )
    except requests.RequestException:
        return []


@router.post("/settings/models/openai")
def list_openai_models(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    api_key = stored_key_for(runtime_env, "OPENAI_API_KEY", payload.openai_api_key, payload.openai_base_url)
    base_url = resolve_runtime_value(runtime_env, "OPENAI_BASE_URL", payload.openai_base_url)
    models = _list_openai_models(api_key, base_url)
    return {"ok": bool(models), "models": models}


@router.post("/settings/models/ollama")
def list_ollama_models(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    ollama_url = resolve_runtime_value(runtime_env, "OLLAMA_URL", payload.ollama_url)
    models = _list_ollama_models(ollama_url)
    return {"ok": bool(models), "models": models}


@router.post("/settings/models/anthropic")
def list_anthropic_models(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    api_key = resolve_runtime_value(runtime_env, "ANTHROPIC_API_KEY", payload.anthropic_api_key)
    models = _list_anthropic_models(api_key)
    return {"ok": bool(models), "models": models}


@router.post("/settings/test/mealie")
def test_mealie_settings(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    mealie_url = normalize_mealie_url(resolve_runtime_value(runtime_env, "MEALIE_URL", payload.mealie_url))
    mealie_api_key = stored_key_for(runtime_env, "MEALIE_API_KEY", payload.mealie_api_key, payload.mealie_url)
    if not mealie_url or not mealie_api_key:
        return {
            "ok": False,
            "detail": with_retired_mealie_hint(
                "Mealie URL and API key are required. To test a different URL, enter its API key too.",
                retired_mealie_hint(services.state),
            ),
        }
    ok, detail, capabilities = _test_mealie_connection(mealie_url, mealie_api_key)
    result: dict[str, Any] = {"ok": ok, "detail": detail}
    if capabilities:
        result["capabilities"] = capabilities
    return result


# The name of the key CookDex makes, so it's easy to find and revoke in Mealie,
# and the document that remembers which ones it made.
_CREATED_KEY_NAME = "CookDex"
_CREATED_KEYS_DOC = "mealie_created_keys"
# Held for a whole sign-in, so one can't delete the key another has just saved.
_SIGN_IN_LOCK = Lock()
_USE_A_KEY = "Use an API key instead: in Mealie, open your profile, then API Tokens."


def _failed(detail: str) -> dict[str, Any]:
    return {"ok": False, "detail": detail}


def _account_note(user: Any) -> str:
    """What the signed-in account can't do, when some jobs need it."""
    if not isinstance(user, dict) or user.get("admin"):
        return ""
    if user.get("canManage") and user.get("canOrganize"):
        return " This account isn't a Mealie admin, so CookDex can't make backups with it."
    return (
        " This account can't manage its Mealie group, so jobs that merge or edit tags, foods and units, "
        "and backups, may be refused. Sign in with an admin account to use everything."
    )


class _Refused(Exception):
    """Why Mealie couldn't be signed in to, in words for the page."""


def _sign_in_to_mealie(base_url: str, username: str, password: str) -> str:
    """A session token for this account. The password is sent once, and only to the address entered."""
    client = _checking_client(base_url)
    try:
        about = client.request("GET", "/app/about", timeout=12)
        if 300 <= about.status_code < 400:
            raise _Refused(_redirect_message(about, base_url))
        try:
            info = about.json() if about.status_code < 400 else None
        except ValueError:
            info = None
        if not isinstance(info, dict) or "version" not in info:
            raise _Refused(_NOT_MEALIE)
        if info.get("allowPasswordLogin") is False:
            raise _Refused(f"This Mealie doesn't allow signing in with a password. {_USE_A_KEY}")
        answer = client.sign_in(username, password)
    except requests.RequestException as exc:
        raise _Refused(_unreachable_message(base_url, exc)) from exc
    if answer.status_code == 423:
        raise _Refused("Mealie locked this account after too many wrong passwords. Wait, or ask a Mealie admin to unlock it.")
    if answer.status_code in (400, 401, 403, 422):
        message = "Mealie didn't accept that username and password."
        if info.get("enableOidc"):
            provider = info.get("oidcProviderName") or "single sign-on"
            message += f" If you sign in to Mealie with {provider}, use an API key instead."
        raise _Refused(message)
    try:
        token = str(answer.json().get("access_token") or "") if answer.status_code == 200 else ""
    except (ValueError, AttributeError):
        token = ""
    if not token:
        raise _Refused(f"Mealie didn't sign in (HTTP {answer.status_code}). {_USE_A_KEY}")
    return token


def _listed_keys(client: MealieApiClient) -> list[dict[str, Any]]:
    """The signed-in account's API keys, as Mealie lists them (without the keys themselves)."""
    try:
        user = client.request_json("GET", "/users/self", timeout=12)
    except requests.RequestException:
        return []
    listed = user.get("tokens") if isinstance(user, dict) else None
    return [
        {"id": entry["id"], "name": entry.get("name"), "createdAt": entry.get("createdAt")}
        for entry in (listed if isinstance(listed, list) else [])
        if isinstance(entry, dict) and isinstance(entry.get("id"), int)
    ]


@router.post("/settings/connect/mealie")
def connect_mealie(
    payload: MealieSignInRequest,
    session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    """Sign in to Mealie once, make an API key for CookDex, and save only the key."""
    if services.settings.weak_master_key:
        return _failed(f"Cannot store secrets: {_WEAK_KEY_DETAIL}")
    try:
        base_url = _validate_service_url(normalize_mealie_url(payload.mealie_url), allow_private=True)
    except ValueError as exc:
        return _failed(str(exc))
    with _SIGN_IN_LOCK:
        return _connect_with_new_key(payload, base_url, session, services)


def _connect_with_new_key(
    payload: MealieSignInRequest, base_url: str, session: dict[str, Any], services: Services
) -> dict[str, Any]:
    try:
        token = _sign_in_to_mealie(base_url, payload.username.strip(), payload.password.get_secret_value())
    except _Refused as exc:
        return _failed(str(exc))

    member = _checking_client(base_url, token)
    try:
        key = member.create_api_key(_CREATED_KEY_NAME)
    except requests.RequestException:
        return _failed(f"Signed in, but Mealie didn't make an API key. {_USE_A_KEY}")

    def discard(key_id: Any) -> None:
        with suppress(requests.RequestException):  # still listed in Mealie under its name
            member.delete_api_key(key_id)

    try:
        ok, detail, capabilities = _test_mealie_connection(base_url, str(key["token"]))
        if not ok:
            discard(key.get("id"))
            return _failed(detail)
        saved = put_settings(
            SettingsUpdateRequest(env={"MEALIE_URL": payload.mealie_url, "MEALIE_API_KEY": str(key["token"])}), session, services)
    except Exception:
        if build_runtime_env(services.state, services.cipher).get("MEALIE_API_KEY") != key["token"]:
            discard(key.get("id"))  # it wasn't saved, so nothing uses it
        raise
    # Signing in again replaces the keys made before, so they don't pile up.
    # Mealie can give a deleted key's id to the next one, so only a key it
    # still lists exactly as CookDex noted it is CookDex's own. A running job
    # keeps the key it started with, so then they wait for the next sign-in.
    remembered = services.state.get_document(_CREATED_KEYS_DOC)
    earlier = remembered.get("keys") if isinstance(remembered, dict) and remembered.get("address") == base_url else None
    listed = _listed_keys(member)
    ours = [entry for entry in earlier or [] if entry in listed]
    if not services.runner.is_running():
        for entry in ours:
            discard(entry["id"])
        ours = []
    ours += [entry for entry in listed if entry["id"] == key.get("id")]
    services.state.set_document(_CREATED_KEYS_DOC, {"address": base_url, "keys": ours})
    return {"ok": True, "detail": detail + capabilities["account_note"], "capabilities": capabilities, "settings": saved}


@router.post("/settings/test/openai")
def test_openai_settings(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    openai_api_key = stored_key_for(runtime_env, "OPENAI_API_KEY", payload.openai_api_key, payload.openai_base_url)
    openai_model = resolve_runtime_value(runtime_env, "OPENAI_MODEL", payload.openai_model) or OPENAI_DEFAULT_MODEL
    openai_base_url = resolve_runtime_value(runtime_env, "OPENAI_BASE_URL", payload.openai_base_url)
    ok, detail = _test_openai_connection(openai_api_key, openai_model, openai_base_url)
    return {"ok": ok, "detail": detail, "model": openai_model}


@router.post("/settings/test/ollama")
def test_ollama_settings(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    ollama_url = resolve_runtime_value(runtime_env, "OLLAMA_URL", payload.ollama_url)
    ollama_model = resolve_runtime_value(runtime_env, "OLLAMA_MODEL", payload.ollama_model)
    ok, detail = _test_ollama_connection(ollama_url, ollama_model)
    return {"ok": ok, "detail": detail, "model": ollama_model}


@router.post("/settings/test/anthropic")
def test_anthropic_settings(
    payload: ProviderConnectionTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    anthropic_api_key = resolve_runtime_value(runtime_env, "ANTHROPIC_API_KEY", payload.anthropic_api_key)
    anthropic_model = resolve_runtime_value(runtime_env, "ANTHROPIC_MODEL", payload.anthropic_model)
    ok, detail = _test_anthropic_connection(anthropic_api_key, anthropic_model)
    return {"ok": ok, "detail": detail, "model": anthropic_model}


def _test_db_connection(runtime_env: dict[str, str]) -> tuple[bool, str]:
    from cookdex.db_client import MealieDBClient, db_config

    try:
        config = db_config(runtime_env)
    except ValueError as exc:
        return False, str(exc)
    if config is None:
        return False, "Add a connection string first."
    try:
        with MealieDBClient(config, record=False) as db:
            row = db._db.execute("SELECT COUNT(*) FROM recipes").fetchone()
    except Exception as exc:
        return False, connection_failure_reason(exc, config)
    count = int(row[0]) if row else 0
    record_db_problem("")  # it works now, so the last job's reason is out of date
    return True, f"Connected to {config.describe()}. It holds {count:,} recipes."


@router.post("/settings/test/db")
def test_db_settings(
    payload: DbTestRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    # Test what's on the page, even before it's saved.
    overrides = {
        "MEALIE_DB_URL": payload.db_url,
        "MEALIE_DB_SSH_HOST": payload.ssh_host,
        "MEALIE_DB_SSH_USER": payload.ssh_user,
        "MEALIE_DB_SSH_KEY": payload.ssh_key,
    }
    stored = dict(runtime_env)
    for key, value in overrides.items():
        if value is not None:
            runtime_env[key] = value
    # The stored URL (with its password) only goes through the SSH host and
    # user it was saved with. To test another, type the URL as well.
    if payload.db_url is None and _ssh_endpoint_changed(stored, runtime_env, _SSH_ENDPOINT_KEYS):
        for key in (_DB_URL_KEY, "MEALIE_PG_PASS"):
            runtime_env.pop(key, None)
    ok, detail = _test_db_connection(runtime_env)
    return {"ok": ok, "detail": detail}


# ------------------------------------------------------------------
# DB auto-detect via SSH
# ------------------------------------------------------------------

# Mealie container env vars → CookDex env var names

@router.post("/settings/detect/db")
def detect_db_settings(
    payload: DbDetectRequest,
    _session: dict[str, Any] = Depends(require_owner_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    ssh_host = resolve_runtime_value(runtime_env, "MEALIE_DB_SSH_HOST", payload.ssh_host)
    ssh_user = resolve_runtime_value(runtime_env, "MEALIE_DB_SSH_USER", payload.ssh_user) or "root"
    ssh_key = resolve_runtime_value(runtime_env, "MEALIE_DB_SSH_KEY", payload.ssh_key) or "~/.ssh/cookdex_mealie"

    if not ssh_host:
        return {"ok": False, "detail": "SSH host is required. Configure it in the fields above.", "detected": {}}

    if services.settings.weak_master_key:
        return {"ok": False, "detail": f"Detect saves the database password it finds, so it can't run: {_WEAK_KEY_DETAIL}",
                "detected": {}}

    try:
        ok, detail, detected = _detect_db_credentials(ssh_host, ssh_user, ssh_key)
        fields = legacy_db_fields({"MEALIE_DB_TYPE": "postgres", **detected}) if ok else None
        if fields is None:
            return {"ok": ok, "detail": detail, "detected": {}}
        if fields.get("kind") != "postgres":
            # Mealie's SQLite file is inside its container, out of the tunnel's
            # reach; saving it would only replace a working string.
            return {
                "ok": False,
                "detail": "This Mealie keeps its data in SQLite, a file inside its own container that CookDex "
                "can't reach over SSH. Nothing was saved. Direct database needs Mealie on PostgreSQL.",
                "detected": {},
            }
        # The connection string holds the database password, so it is saved
        # here, encrypted like any secret, and never sent to the browser.
        # The SSH host, user and key it came through are saved with it, by
        # the same save Settings uses: a saved URL belongs to the SSH host
        # it was found through.
        found_url = build_db_url(fields)
        before = services.state.list_encrypted_secrets().get(_DB_URL_KEY)
        try:
            replaced = before is not None and services.cipher.decrypt(before) != found_url
        except ValueError:
            replaced = True  # unreadable, so it's replaced either way
        saved = put_settings(
            SettingsUpdateRequest(
                settings={_SSH_HOST_KEY: ssh_host, "MEALIE_DB_SSH_USER": ssh_user, "MEALIE_DB_SSH_KEY": ssh_key},
                secrets={_DB_URL_KEY: found_url},
            ),
            _session,
            services,
        )
        found = {
            "host": str(fields.get("host") or ""),
            "port": int(fields.get("port") or 5432),
            "database": str(fields.get("database") or ""),
            "user": str(fields.get("user") or ""),
            "password_found": bool(fields.get("password")),
        }
        where = f"{found['user']}@{found['host']}:{found['port']}/{found['database']}"
        password = "with its password" if found["password_found"] else "but no password was found"
        return {
            "ok": True,
            "detail": (
                f"{detail} Saved {where}, {password}"
                + (", replacing the connection string saved before" if replaced else "")
                + ". Use Test connection to check it."
            ),
            "detected": found,
            "saved": True,
            "settings": saved,
        }
    except HostKeyChangedError as exc:
        return {"ok": False, "detail": describe_connection_error(exc, ssh=f"{ssh_user}@{ssh_host}"), "detected": {}}
    except Exception:
        return {"ok": False, "detail": "Detection failed unexpectedly.", "detected": {}}


# ------------------------------------------------------------------
# Dredger Sites CRUD
# ------------------------------------------------------------------

def _get_dredger_store():
    from cookdex.recipe_dredger.storage import DredgerStore
    return DredgerStore()


@router.get("/settings/dredger-sites")
def list_dredger_sites(
    _session: dict[str, Any] = Depends(require_editor_session),
    _services: Services = Depends(require_services),
) -> dict[str, Any]:
    store = _get_dredger_store()
    sites = store.get_all_sites()
    # Auto-seed defaults on first access if table is empty
    if not sites:
        from cookdex.recipe_dredger.sites import DEFAULT_SITES
        # Suggested sources start switched off; people choose what to crawl.
        store.seed_defaults(DEFAULT_SITES, enabled=False)
        sites = store.get_all_sites()
    return {"sites": sites}


@router.post("/settings/dredger-sites")
def add_dredger_site(
    payload: DredgerSiteCreateRequest,
    _session: dict[str, Any] = Depends(require_editor_session),
    _services: Services = Depends(require_services),
) -> dict[str, Any]:
    url = payload.url.strip().rstrip("/")
    if not url.startswith("http://") and not url.startswith("https://"):
        raise HTTPException(status_code=422, detail="URL must start with http:// or https://")

    # Validate URL is reachable and has a sitemap
    validation = _validate_dredger_site_url(url)
    if not validation["reachable"]:
        raise HTTPException(
            status_code=422,
            detail=validation.get("error") or "CookDex couldn't reach this site.",
        )
    if not validation["sitemap_found"]:
        raise HTTPException(
            status_code=422,
            detail="No sitemap found. The dredger needs a sitemap to discover recipes. Check that this is a recipe blog with a sitemap.xml.",
        )

    store = _get_dredger_store()
    try:
        site_id = store.add_site(url, label=payload.label, group=payload.group)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="This site URL already exists.")

    return {
        "id": site_id,
        "url": url,
        "validation": validation,
    }


@router.delete("/settings/dredger-sites/{site_id}")
def delete_dredger_site(
    site_id: int,
    _session: dict[str, Any] = Depends(require_editor_session),
    _services: Services = Depends(require_services),
) -> dict[str, Any]:
    store = _get_dredger_store()
    deleted = store.delete_site(site_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Site not found.")
    return {"ok": True}


def _site_refused_message(status: int) -> str:
    """What a recipe site's error answer means for adding it, in plain words."""
    if status in (401, 403, 406):
        return (
            f"This site refused CookDex (HTTP {status}). Some sites block automated visitors. "
            "Check that the site's terms allow it, or try again later."
        )
    if status == 404:
        return f"Nothing was found at this address (HTTP {status}). Check it's the site's home page or its recipe section."
    if status == 429:
        return f"The site asked CookDex to slow down (HTTP {status}). Try again in a few minutes."
    if status >= 500:
        return f"The site had a problem answering (HTTP {status}). Try again later."
    return f"The site answered with HTTP {status}, so CookDex can't use it."


def _site_connection_message(exc: requests.RequestException) -> str:
    if isinstance(exc, requests.Timeout):
        return "The site took too long to answer. Try again later."
    if getattr(exc, "response", None) is not None:
        return _site_refused_message(exc.response.status_code)
    return "CookDex couldn't connect to this site. Check the address, and that CookDex can reach the internet."


def _validate_dredger_site_url(url: str) -> dict[str, Any]:
    """Check if a site URL is reachable and has a crawlable sitemap."""
    result: dict[str, Any] = {"reachable": False, "sitemap_found": False, "error": ""}
    try:
        validated_url = _validate_service_url(url)
    except ValueError:
        result["error"] = "Site URL is invalid or points to a blocked address."
        return result

    # The same session and sitemap lookup the dredger uses, so a source that
    # passes here is one the dredger can crawl.
    from ...recipe_dredger.crawler import SitemapCrawler
    from ...recipe_dredger.rate_limiter import get_crawl_session

    with get_crawl_session(retry=False) as session:
        try:
            resp = request_with_url_validation(session, "HEAD", validated_url, timeout=10)
            if resp.status_code >= 400:
                # Some sites refuse HEAD but answer GET.
                resp = request_with_url_validation(session, "GET", validated_url, timeout=10, stream=True)
                resp.close()
            result["reachable"] = resp.status_code < 400
            if not result["reachable"]:
                result["error"] = _site_refused_message(resp.status_code)
                return result
        except requests.RequestException as exc:
            result["error"] = _site_connection_message(exc)
            return result

        result["sitemap_found"] = SitemapCrawler(session, store=None).find_sitemap(validated_url) is not None

    return result


@router.post("/settings/dredger-sites/validate")
async def validate_dredger_sites(
    payload: DredgerSitesValidateRequest,
    _session: dict[str, Any] = Depends(require_editor_session),
    _services: Services = Depends(require_services),
) -> dict[str, Any]:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    store = _get_dredger_store()
    all_sites = store.get_all_sites()

    if payload.site_ids:
        target_ids = set(payload.site_ids)
        sites_to_check = [s for s in all_sites if s["id"] in target_ids]
    else:
        sites_to_check = all_sites

    def _check_one(site: dict[str, Any]) -> dict[str, Any]:
        validation = _validate_dredger_site_url(site["url"])
        return {"id": site["id"], "url": site["url"], **validation}

    loop = asyncio.get_event_loop()
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [loop.run_in_executor(pool, _check_one, s) for s in sites_to_check]
        results = await asyncio.gather(*futures)

    return {"results": list(results)}
