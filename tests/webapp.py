"""Build a CookDex web app on a throwaway state database, and sign in to it."""
from __future__ import annotations

import importlib
import json
from dataclasses import replace
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from cookdex.webui_server import settings

BASE = "/cookdex/api/v1"
CSRF = {"X-Requested-With": "XMLHttpRequest"}
OWNER = ("admin", "Secret-pass1")


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def seed_config_root(root: Path) -> None:
    taxonomy = {
        "categories": [{"name": "Dinner"}],
        "tags": [{"name": "Italian"}],
        "cookbooks": [],
        "labels": [],
        "tools": [],
        "units_aliases": [],
    }
    for name, data in taxonomy.items():
        # Old taxonomy file layouts; nothing reads configs/taxonomy/ any more
        # (archived in docs/archive/taxonomy), kept so tests start from a
        # config root shaped like an upgraded install.
        write_json(root / "configs" / "taxonomy" / f"{name}.json", data)
        write_json(root / "taxonomy" / f"{name}.json", data)


def make_app(tmp_path: Path, monkeypatch, **env: str | None):
    """A fresh app and its config root, with the owner account already made.

    Keyword arguments override the environment below; ``None`` unsets a variable.
    """
    config_root = tmp_path / "repo"
    seed_config_root(config_root)
    values = {
        "MO_WEBUI_MASTER_KEY": Fernet.generate_key().decode("utf-8"),
        "WEB_BOOTSTRAP_PASSWORD": OWNER[1],
        "WEB_BOOTSTRAP_USER": OWNER[0],
        "WEB_STATE_DB_PATH": str(tmp_path / "state.db"),
        "WEB_BASE_PATH": "/cookdex",
        "WEB_CONFIG_ROOT": str(config_root),
        "WEB_COOKIE_SECURE": "false",
        # The discard port: nothing answers, so nothing on this machine is ever called.
        "MEALIE_URL": "http://127.0.0.1:9/api",
        "MEALIE_API_KEY": "placeholder",
        **env,
    }
    for key, value in values.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    # Run logs normally go to the repo's logs/ folder. Patched before the reload
    # below, so the app imports this version.
    load_settings = settings.load_webui_settings
    monkeypatch.setattr(settings, "load_webui_settings", lambda: replace(load_settings(), logs_dir=tmp_path / "logs"))
    app_module = importlib.import_module("cookdex.webui_server.app")
    importlib.reload(app_module)
    return app_module.create_app(), config_root


def login(client: TestClient) -> None:
    login_as(client, *OWNER)


def login_as(client: TestClient, username: str, password: str) -> None:
    response = client.post(f"{BASE}/auth/login", json={"username": username, "password": password}, headers=CSRF)
    assert response.status_code == 200


def finished_run(state, run_id, task_id, options, results, tmp_path: Path) -> None:
    state.create_run(run_id, task_id, options, "admin", None, str(tmp_path / f"{run_id}.log"))
    state.update_run_status(run_id, status="succeeded", finished_at="2026-09-26T10:00:00Z")
    state.set_run_results(run_id, results)
