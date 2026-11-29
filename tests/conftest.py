import functools
import sys

import pytest

from tests import webapp


@pytest.fixture(autouse=True)
def disable_live_update_requests(monkeypatch):
    """App tests must not contact GitHub; checker tests use explicit mock sessions."""
    monkeypatch.setenv('UPDATE_CHECK_ENABLED', 'false')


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


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path, monkeypatch):
    """Jobs keep files next to state.db (deleted-recipe copies, dredger.db); keep them out of the repo."""
    if not __import__("os").environ.get("WEB_STATE_DB_PATH"):
        monkeypatch.setenv("WEB_STATE_DB_PATH", str(tmp_path / "state-dir" / "state.db"))


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    """``make_app(**env)`` builds a fresh app and returns it with its config root; see tests/webapp.py."""
    return functools.partial(webapp.make_app, tmp_path, monkeypatch)
