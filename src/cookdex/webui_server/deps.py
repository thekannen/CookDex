from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import Depends, HTTPException, Request

from .env_catalog import ENV_SPEC_BY_KEY, EnvVarSpec
from .runner import RunQueueManager
from .scheduler import SchedulerService
from .security import SecretCipher
from .settings import WebUISettings
from .state import StateStore
from .tasks import TaskRegistry

_ENV_KEY_RE = re.compile(r"^[A-Z0-9_]+$")
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,64}$")
ROLE_OWNER = "owner"
ROLE_EDITOR = "editor"


def is_catalog_env_key(key: str) -> bool:
    """Return True if *key* is a known env-catalog variable.

    Stored settings and secrets are injected into task subprocess
    environments, so only keys the catalog declares may be persisted or
    exported — an arbitrary key would let the caller set PATH, PYTHONPATH,
    LD_PRELOAD, and similar interpreter-controlling variables.
    """
    return bool(_ENV_KEY_RE.match(key)) and key in ENV_SPEC_BY_KEY


@dataclass(frozen=True)
class Services:
    settings: WebUISettings
    state: StateStore
    registry: TaskRegistry
    runner: RunQueueManager
    scheduler: SchedulerService
    cipher: SecretCipher
    ui_root: Path
    update_checker: Any = None
    # Required by /auth/register while no account exists (see setup_code.py).
    # None when an account already existed at startup.
    setup_code: Any = None


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _expired(expires_at: str) -> bool:
    try:
        dt = _parse_iso(expires_at)
    except (ValueError, TypeError):
        return True
    return dt <= datetime.now(timezone.utc)


def require_services(request: Request) -> Services:
    services = getattr(request.app.state, "services", None)
    if services is None:
        raise RuntimeError("Web UI services are not initialized.")
    return services


def _force_reset_request_allowed(request: Request, username: str) -> bool:
    path = request.url.path.rstrip("/")
    if path.endswith("/auth/session") or path.endswith("/auth/logout"):
        return True

    if request.method.upper() != "POST":
        return False

    parts = path.strip("/").split("/")
    if len(parts) < 3:
        return False
    return (
        parts[-3] == "users"
        and unquote(parts[-2]) == username
        and parts[-1] == "reset-password"
    )


def require_session(request: Request, services: Services = Depends(require_services)) -> dict[str, Any]:
    token = request.cookies.get(services.settings.cookie_name, "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    # Expired rows are swept by the scheduler's housekeeping job rather than
    # on every request; the _expired() check below is what actually enforces
    # session lifetime, so a not-yet-swept row is still rejected here.
    session = services.state.get_session(token)
    if session is None:
        raise HTTPException(status_code=401, detail="Invalid session.")
    if _expired(str(session["expires_at"])):
        services.state.delete_session(token)
        raise HTTPException(status_code=401, detail="Session expired.")
    user = services.state.get_user(str(session["username"]))
    if user is None:
        services.state.delete_session(token)
        raise HTTPException(status_code=401, detail="Invalid session.")
    if bool(user.get("force_password_reset")) and not _force_reset_request_allowed(
        request,
        str(user["username"]),
    ):
        raise HTTPException(status_code=403, detail="Password reset required.")
    return {**session, "role": user["role"]}


def _require_role(session: dict[str, Any], allowed_roles: set[str]) -> dict[str, Any]:
    # RBAC here is intentionally scoped to authenticated Web UI HTTP requests.
    # Scheduler dispatch, runner subprocesses, CLI flows, and external API keys
    # are outside this enforcement layer.
    role = str(session.get("role") or "").strip().lower()
    if role not in allowed_roles:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")
    return session


def require_editor_session(session: dict[str, Any] = Depends(require_session)) -> dict[str, Any]:
    return _require_role(session, {ROLE_OWNER, ROLE_EDITOR})


def require_owner_session(session: dict[str, Any] = Depends(require_session)) -> dict[str, Any]:
    return _require_role(session, {ROLE_OWNER})


def normalize_username(raw: str) -> str:
    username = raw.strip()
    if not _USERNAME_RE.match(username):
        raise HTTPException(
            status_code=422,
            detail="Username must be 3-64 characters and use letters, numbers, underscore, dot, or dash.",
        )
    return username


# A stored key only goes to the address it was saved with. Without this, an
# owner could point the address at their own server and have the next test
# or job send the key there.
KEY_ADDRESS: dict[str, str] = {
    "MEALIE_API_KEY": "MEALIE_URL",
    "OPENAI_API_KEY": "OPENAI_BASE_URL",
    "MEALIE_PG_PASS": "MEALIE_PG_HOST",
}
_ADDRESS_DEFAULTS: dict[str, str] = {
    "OPENAI_BASE_URL": "https://api.openai.com/v1",
    "MEALIE_PG_HOST": "localhost",
}


def comparable_address(address_key: str, value: str | None) -> str:
    """Normalize an address so cosmetic differences don't count as a change."""
    from ..config import normalize_mealie_url

    text = str(value or "").strip().rstrip("/")
    if not text:
        text = _ADDRESS_DEFAULTS.get(address_key, "")
    if address_key == "MEALIE_URL":
        text = normalize_mealie_url(text)
    return text.lower()


def key_follows_address(address_key: str, old: str | None, new: str | None) -> bool:
    """True when a key saved for ``old`` may be used with ``new``.

    A key that was never tied to an address (none set when it was saved) can
    be used with the first one entered.
    """
    old_cmp = comparable_address(address_key, old)
    return not old_cmp or old_cmp == comparable_address(address_key, new)


def stored_key_for(
    runtime_env: dict[str, str],
    key: str,
    supplied_key: str | None,
    supplied_address: str | None,
) -> str:
    """The key to use for a connection test.

    A key typed on the page is always used. Otherwise the stored key is used
    only if the address being tested is the stored one.
    """
    if supplied_key is not None and supplied_key.strip():
        return supplied_key.strip()
    if supplied_key is not None:
        return ""
    address_key = KEY_ADDRESS[key]
    if supplied_address is not None and not key_follows_address(
        address_key, runtime_env.get(address_key, ""), supplied_address
    ):
        return ""
    return str(runtime_env.get(key, "")).strip()


def build_runtime_env(state: StateStore, cipher: SecretCipher) -> dict[str, str]:
    from ..config import normalize_mealie_url
    from .env_catalog import ENV_VAR_SPECS

    # Start with non-empty, non-secret env-catalog defaults as a baseline
    # so subprocesses see the same values the user sees in the Settings UI.
    env: dict[str, str] = {}
    for spec in ENV_VAR_SPECS:
        if not spec.secret and spec.default:
            env[spec.key] = spec.default

    # os.environ values override catalog defaults
    for spec in ENV_VAR_SPECS:
        raw = os.environ.get(spec.key, "").strip()
        if raw:
            env[spec.key] = raw

    # UI-saved settings override os.environ. Only catalog keys are honored:
    # stored settings reach the runner's subprocess environment, so accepting
    # arbitrary keys here would let PATH/PYTHONPATH/LD_PRELOAD be redefined.
    for key, value in state.list_settings().items():
        if is_catalog_env_key(key):
            env[key] = str(value)

    # UI-saved encrypted secrets override everything
    encrypted = state.list_encrypted_secrets()
    for key, encrypted_value in encrypted.items():
        if not is_catalog_env_key(key):
            continue
        try:
            env[key] = cipher.decrypt(encrypted_value)
        except ValueError:
            continue
    # A key that only exists in the container environment belongs to the
    # address set there. If Settings now points somewhere else, leave it out.
    for key, address_key in KEY_ADDRESS.items():
        if key in encrypted or key not in env:
            continue
        if not key_follows_address(address_key, os.environ.get(address_key, ""), env.get(address_key, "")):
            env.pop(key, None)
    if env.get("MEALIE_URL"):
        env["MEALIE_URL"] = normalize_mealie_url(env["MEALIE_URL"])
    return env


def enforce_safety(
    services: Services,
    task_id: str,
    options: dict[str, Any],
    *,
    confirmed_by_owner: bool = False,
) -> None:
    """Block live (writing) runs unless the task policy allows them.

    The stored policy governs unattended and editor-started runs. An owner who
    confirmed a single manual run in the UI may run it without changing policy.
    """
    try:
        execution = services.registry.build_execution(task_id, options)
    except (ValueError, KeyError) as exc:
        # Bad or missing options are the caller's mistake, not a server error.
        detail = exc.args[0] if exc.args else str(exc)
        raise HTTPException(status_code=422, detail=str(detail)) from exc
    if not execution.dangerous_requested or confirmed_by_owner:
        return
    from .tasks import WORKFLOW_TASK, policy_key

    policies = services.state.list_task_policies()
    task_policy = policies.get(policy_key(task_id, options), {"allow_dangerous": False})
    if not bool(task_policy.get("allow_dangerous")):
        what = "This automation changes Mealie" if task_id == WORKFLOW_TASK else f"Live runs of '{task_id}' change Mealie"
        raise HTTPException(
            status_code=403,
            detail=f"{what}, so an owner has to approve it first. An owner can also confirm a single run.",
        )


def refuse_workflow(task_id: str) -> None:
    """Automations start only from the Automations routes, from what is saved there."""
    from .tasks import WORKFLOW_TASK

    if task_id == WORKFLOW_TASK:
        raise HTTPException(status_code=403, detail="Automations are run and scheduled from the Automations page.")


def task_unavailable_reason(services: Services, task_id: str) -> str:
    """Why the connected backend can't run this task, or '' if it can."""
    from ..providers import ProviderError, describe_backend
    from .responsible_use import blocked_reason

    reason = blocked_reason(services.state, task_id)
    if reason:
        return reason
    from .tasks import TASK_REQUIREMENTS

    env = build_runtime_env(services.state, services.cipher)
    try:
        provider = describe_backend(env)
    except ProviderError as exc:
        return str(exc)
    have = {capability.value for capability in provider.capabilities()}
    missing = [need for need in TASK_REQUIREMENTS.get(task_id, ()) if need not in have]
    if not missing:
        return ""
    return f"{provider.display_name} doesn't support {', '.join(m.replace('_', ' ') for m in missing)}."


def require_task_available(services: Services, task_id: str) -> None:
    reason = task_unavailable_reason(services, task_id)
    if reason:
        raise HTTPException(status_code=409, detail=reason)


def resolve_runtime_value(runtime_env: dict[str, str], key: str, override: str | None = None) -> str:
    if override is not None:
        return str(override).strip()
    return str(runtime_env.get(key, "")).strip()


def value_from_runtime(
    spec: EnvVarSpec,
    settings: dict[str, Any],
    secrets: dict[str, str],
    cipher: SecretCipher,
) -> tuple[str, str, bool]:
    if spec.secret:
        if spec.key in secrets:
            encrypted = secrets[spec.key]
            try:
                cipher.decrypt(encrypted)
                return "********", "ui_secret", True
            except ValueError:
                return "********", "ui_secret_invalid", True
        if os.environ.get(spec.key, "").strip():
            return "********", "environment", True
        if spec.default:
            return "********", "default", False
        return "", "unset", False

    if spec.key in settings:
        return str(settings[spec.key]), "ui_setting", True
    raw_env = os.environ.get(spec.key)
    if raw_env is not None and raw_env != "":
        return str(raw_env), "environment", True
    if spec.default != "":
        return spec.default, "default", False
    return "", "unset", False


def env_payload(state: StateStore, cipher: SecretCipher) -> dict[str, Any]:
    from .env_catalog import ENV_VAR_SPECS

    settings = state.list_settings()
    secrets = state.list_encrypted_secrets()
    payload: dict[str, Any] = {}
    for spec in ENV_VAR_SPECS:
        value, source, has_value = value_from_runtime(spec, settings, secrets, cipher)
        payload[spec.key] = {
            "key": spec.key,
            "label": spec.label,
            "group": spec.group,
            "value": value,
            "source": source,
            "secret": spec.secret,
            "has_value": has_value,
            "default": spec.default,
            "description": spec.description,
            "choices": list(spec.choices),
            "hidden": spec.hidden,
            # Saved here and also set in the container environment: the value
            # here wins, so the page says the compose entry can go.
            "environment_too": source.startswith("ui_") and bool(os.environ.get(spec.key, "").strip()),
        }
    return payload
