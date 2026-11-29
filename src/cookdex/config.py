import atexit
import os
from pathlib import Path

from dotenv import dotenv_values


def _looks_like_repo_root(path: Path) -> bool:
    # The suggested Discover sites ship in every checkout and image.
    return (path / "configs" / "default_sites.json").is_file()


def _discover_repo_root() -> Path:
    env_root = os.environ.get("COOKDEX_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if candidate.exists():
            return candidate

    source_root = Path(__file__).resolve().parents[2]
    for candidate in (Path.cwd(), Path("/app"), source_root):
        if _looks_like_repo_root(candidate):
            return candidate
    return source_root


REPO_ROOT = _discover_repo_root()
ENV_FILE = REPO_ROOT / ".env"
MEALIE_URL_PLACEHOLDER = "http://your.server.ip.address:9000/api"


def load_env_file(path):
    if not path.exists():
        return

    for key, value in dotenv_values(path).items():
        key = str(key or "").strip()
        if not key or value is None:
            continue
        os.environ.setdefault(key, str(value))


load_env_file(ENV_FILE)


def to_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off", ""}:
            return False
    raise ValueError(f"Invalid boolean value: {value}")


def env_bool(name, default, *, on_unknown):
    """An on/off environment variable.

    Unset or blank gives *default*. A value that is neither an on word
    (1, true, yes, on) nor an off word (0, false, no, off) gives *on_unknown*.
    """
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return on_unknown


def _env_number(name, default, cast, *, strict, env, warn):
    raw = str((os.environ if env is None else env).get(name, "") or "").strip()
    if not raw:
        return default
    try:
        return cast(raw)
    except ValueError:
        if strict:
            raise
        if warn is not None:
            warn(f"{name}={raw!r} isn't a valid number; using {default}.")
        return default


def env_int(name, default, *, strict, env=None, warn=None):
    """A whole-number environment variable; unset or blank gives *default*.

    A value that isn't a whole number raises ValueError when *strict*, and
    otherwise gives *default*, telling *warn* about it if given. Ranges are the
    caller's business.
    """
    return _env_number(name, default, int, strict=strict, env=env, warn=warn)


def env_float(name, default, *, strict, env=None, warn=None):
    """Like :func:`env_int`, for a number that may have decimals."""
    return _env_number(name, default, float, strict=strict, env=env, warn=warn)


_DEFAULT_PREVIEW_NOTE = (
    "[info] Preview only: neither --apply nor DRY_RUN was given, so nothing is changed. "
    "Add --apply (or set DRY_RUN=false) to write the changes."
)
_default_preview_announced = False


def preview_only(apply, forced=False):
    """Whether a job run as a module only previews.

    It writes when told to: with --apply, or with DRY_RUN set to false (until
    2026.12.1 a job wrote unless DRY_RUN was true, so a compose file or script
    that says DRY_RUN=false still writes). DRY_RUN=true, or *forced* (a
    --dry-run flag), keeps a preview. A job that previews only because it was
    given neither says so when it starts and when it ends.

    The web app always sets DRY_RUN for the jobs it runs, so this default only
    meets people running a module themselves.
    """
    dry_run = env_or_config("DRY_RUN", None, to_bool)
    if dry_run or forced:
        return True
    if apply or dry_run is False:
        return False
    _announce_default_preview()
    return True


def _announce_default_preview():
    global _default_preview_announced
    if _default_preview_announced:
        return
    _default_preview_announced = True
    print(_DEFAULT_PREVIEW_NOTE, flush=True)
    atexit.register(print, _DEFAULT_PREVIEW_NOTE, flush=True)


def normalize_mealie_url(value):
    """Return the Mealie API base URL for a user-entered address.

    People usually paste the address they open Mealie at. Every Mealie API
    route lives under ``/api``, so append it when missing and drop trailing
    slashes. Blank input stays blank.
    """
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if not url.lower().endswith("/api"):
        url = f"{url}/api"
    return url


def normalize_ollama_url(value):
    """Return the Ollama API base URL for a user-entered address.

    People enter the server address (``http://host:11434``), the API base
    (``.../api``) or the model list they tested (``.../api/tags``). Jobs and the
    connection test both build routes from what this returns, so they always
    call the same server path. Blank input stays blank.
    """
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    lowered = url.lower()
    if lowered.endswith("/api/tags"):
        return url[: -len("/tags")]
    if not lowered.endswith("/api"):
        url = f"{url}/api"
    return url


def require_mealie_url(value):
    if not isinstance(value, str):
        raise RuntimeError(f"MEALIE_URL must be a string, got {type(value).__name__}.")

    url = value.strip()
    if not url or url.lower() == MEALIE_URL_PLACEHOLDER.lower() or "your.server.ip.address" in url.lower():
        raise RuntimeError(
            "MEALIE_URL is not configured. Set MEALIE_URL in .env or the environment."
        )

    return normalize_mealie_url(url)


def env_or_config(env_key, default=None, cast=None):
    """Resolve a setting from env var, falling back to *default*.

    All runtime configuration comes from the UI / env vars, never from config
    files.
    """
    raw_env = os.environ.get(env_key)
    if raw_env is not None and raw_env != "":
        raw = raw_env
        source = f"env '{env_key}'"
    else:
        raw = default
        source = "default"

    if raw is None:
        return None

    if cast is None:
        return raw

    try:
        return cast(raw)
    except Exception as exc:
        raise ValueError(f"Invalid value from {source}: {raw}") from exc


def require_int(value: object, field: str) -> int:
    """An int from a setting value; a clear ValueError names the setting otherwise."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text:
            return int(text)
    raise ValueError(f"Invalid value for '{field}': expected integer-like, got {type(value).__name__}")


def require_float(value: object, field: str) -> float:
    """A float from a setting value; a clear ValueError names the setting otherwise."""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text:
            return float(text)
    raise ValueError(f"Invalid value for '{field}': expected float-like, got {type(value).__name__}")


def secret(env_key, required=False, default=""):
    value = os.environ.get(env_key, default)
    if required and not value:
        raise RuntimeError(
            f"{env_key} is not set. Add it in CookDex Settings, or set it in the container environment."
        )
    return value


# Settings each AI provider needs before it can be used. Ollama's URL has a
# default, so the model is what shows the user actually set it up.
AI_PROVIDER_REQUIREMENTS = {
    "chatgpt": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
    "ollama": ("OLLAMA_URL", "OLLAMA_MODEL"),
}


def ai_provider_ready(provider, env=None):
    """Return True when *provider* is known and all its settings are filled in."""
    source = os.environ if env is None else env
    required = AI_PROVIDER_REQUIREMENTS.get(str(provider or "").strip().lower())
    if not required:
        return False
    return all(str(source.get(key, "") or "").strip() for key in required)


def configured_ai_providers(env=None):
    """Return the providers that are ready to use, in display order."""
    return [name for name in AI_PROVIDER_REQUIREMENTS if ai_provider_ready(name, env)]


DEFAULT_STATE_DB_PATH = "cache/webui/state.db"


def state_db_path():
    """Where the web UI keeps state.db; jobs resolve it the same way.

    WEB_STATE_DB_PATH overrides the default, relative paths are under the
    repository (or /app in the image). The runner passes the variable on to
    jobs, so a job's files next to state.db (like dredger.db) stay together.
    """
    raw = os.environ.get("WEB_STATE_DB_PATH", "").strip() or DEFAULT_STATE_DB_PATH
    return resolve_repo_path(raw).resolve()


def resolve_repo_path(path_value):
    path = Path(path_value)
    if path.is_absolute():
        return path
    return REPO_ROOT / path


# Names earlier releases read for the Mealie address and token. They are no
# longer read: the web app copies them into Settings once at startup
# (settings_migration.import_retired_mealie_env), and anyone still setting
# them is told what happened rather than left to wonder.
RETIRED_MEALIE_ENV = (("MEALIE_BASE_URL", "MEALIE_URL"), ("MEALIE_API_TOKEN", "MEALIE_API_KEY"))


def _group(pairs, one, many):
    """*pairs* of (old, new) names as one sentence; {olds}/{news}/{verb} filled in."""
    olds = " and ".join(old for old, _new in pairs)
    news = " and ".join(new for _old, new in pairs)
    return (one if len(pairs) == 1 else many).format(olds=olds, news=news)


_HINTS = {
    "copied": ("{olds} was copied into Settings as {news}; you can remove {olds} from your compose file.",
               "{olds} were copied into Settings as {news}; you can remove {olds} from your compose file."),
    "ignored": ("{olds} is ignored because {news} is set; you can remove {olds} from your compose file.",
                "{olds} are ignored because {news} are set; you can remove {olds} from your compose file."),
    "unread": ("{olds} is set but no longer read. Use {news} instead, or enter them in Settings.",
               "{olds} are set but no longer read. Use {news} instead, or enter them in Settings."),
}


def retired_mealie_env_hint(env=None, *, copied=(), saved=()):
    """A sentence about retired Mealie variables that are still set, or "".

    *copied* names the new variables CookDex filled from an old one; *saved*
    names those set in Settings. An old name whose new one has a value is
    ignored, and its line can go from the compose file.
    """
    env = os.environ if env is None else env
    groups = {status: [] for status in _HINTS}
    for old, new in RETIRED_MEALIE_ENV:
        if not str(env.get(old) or "").strip():
            continue
        if new in copied:
            groups["copied"].append((old, new))
        elif new in saved or str(env.get(new) or "").strip():
            groups["ignored"].append((old, new))
        else:
            groups["unread"].append((old, new))
    return " ".join(_group(pairs, *_HINTS[status]) for status, pairs in groups.items() if pairs)


def with_retired_mealie_hint(message, hint=None):
    """*message*, followed by the retired-variable hint when there is one.

    *hint* defaults to the one read from the environment alone.
    """
    hint = retired_mealie_env_hint() if hint is None else hint
    return f"{message} {hint}" if hint else message


def resolve_mealie_url():
    primary = os.environ.get("MEALIE_URL", "")
    try:
        return require_mealie_url(primary if primary.strip() else MEALIE_URL_PLACEHOLDER)
    except RuntimeError as exc:
        raise RuntimeError(with_retired_mealie_hint(str(exc))) from None


def resolve_mealie_api_key(required=True):
    key = os.environ.get("MEALIE_API_KEY", "").strip()
    if not key and required:
        raise RuntimeError(with_retired_mealie_hint("MEALIE_API_KEY is empty. Set MEALIE_API_KEY."))
    return key
