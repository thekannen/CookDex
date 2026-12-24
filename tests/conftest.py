import functools
import sys

import pytest

from tests import webapp


@pytest.fixture(autouse=True)
def disable_live_update_requests(monkeypatch):
    """App tests must not contact GitHub; checker tests use explicit mock sessions."""
    monkeypatch.setenv('UPDATE_CHECK_ENABLED', 'false')


@pytest.fixture(autouse=True)
def quiet_default_preview_note(monkeypatch):
    """A module that previews by default prints a note at exit; not from the test process."""
    from cookdex import config

    monkeypatch.setattr(config, "_default_preview_announced", True)


@pytest.fixture(autouse=True)
def reset_mealie_slots():
    """Building an app makes this process take Mealie slots as the web UI; undo that per test."""
    from cookdex import mealie_slots

    yield
    mealie_slots.use_for_web_ui(None)


@pytest.fixture(autouse=True)
def reset_module_state():
    """Start every test with no Discover signing key, no counted sign-ins and no learned AI request formats."""
    # Only modules already imported can hold state, so nothing is imported just to reset it.
    responsible_use = sys.modules.get("cookdex.webui_server.responsible_use")
    if responsible_use:
        assert hasattr(responsible_use, "_signing_key")  # a rename mustn't turn this into a no-op
        responsible_use._signing_key = None
    auth = sys.modules.get("cookdex.webui_server.routers.auth")
    if auth:
        auth._limiter._attempts.clear()
    categorizer = sys.modules.get("cookdex.recipe_categorizer")
    if categorizer:
        categorizer._chatgpt_format_index.clear()
        categorizer._chatgpt_no_temperature.clear()
    kept_recipes = sys.modules.get("cookdex.kept_recipes")
    if kept_recipes:
        assert hasattr(kept_recipes, "_live")
        kept_recipes._live = None
        kept_recipes._unconfirmed.clear()
    provider = sys.modules.get("cookdex.webui_server.routers.provider")
    if provider:
        provider._status_cache.update({"key": None, "at": 0.0, "value": None})


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path, monkeypatch):
    """Jobs keep files next to state.db (deleted-recipe copies, dredger.db); keep them out of the repo.

    Always set, so a WEB_STATE_DB_PATH in the developer's shell or .env can't
    point tests at a real state folder.
    """
    monkeypatch.setenv("WEB_STATE_DB_PATH", str(tmp_path / "state-dir" / "state.db"))


# A checkout-root .env is loaded into os.environ when cookdex.config is
# imported; none of it may reach a test.
_REAL_CONNECTIONS = (
    "MEALIE_DB_URL", "MEALIE_DB_TYPE", "MEALIE_DB_SSH_HOST", "MEALIE_DB_SSH_USER", "MEALIE_DB_SSH_KEY",
    "MEALIE_PG_HOST", "MEALIE_PG_PORT", "MEALIE_PG_DB", "MEALIE_PG_USER", "MEALIE_PG_PASS",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "OLLAMA_URL",
    "MEALIE_BASE_URL", "MEALIE_API_TOKEN",
)


@pytest.fixture(autouse=True)
def no_real_servers(monkeypatch):
    """Every test starts pointed at nothing real: a Mealie on the discard port, no database, no AI keys."""
    monkeypatch.setenv("MEALIE_URL", "http://127.0.0.1:9/api")
    monkeypatch.setenv("MEALIE_API_KEY", "placeholder")
    for key in _REAL_CONNECTIONS:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    """``make_app(**env)`` builds a fresh app and returns it with its config root; see tests/webapp.py."""
    return functools.partial(webapp.make_app, tmp_path, monkeypatch)
