"""A job that can't use the database says so, and Settings shows why (UAT 2026-11-29)."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cookdex import db_client
from cookdex.webui_server.run_grading import grade_run
from tests.webapp import BASE, OWNER, make_app
from tests.webapp import login_as as login


class AuthenticationException(Exception):
    """Named like paramiko's, without importing it."""


@pytest.fixture
def db_set_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MEALIE_DB_URL", "postgresql://mealie:pw-Fallback-9@localhost:5432/mealie")
    monkeypatch.setenv("MEALIE_DB_SSH_HOST", "mealie.lan")
    monkeypatch.setenv("MEALIE_DB_SSH_USER", "cookdex")
    monkeypatch.setenv("WEB_STATE_DB_PATH", str(tmp_path / "data" / "state.db"))
    return tmp_path / "data"


def test_a_refused_tunnel_is_a_warning_with_the_reason(db_set_up: Path, monkeypatch, capsys, tmp_path: Path) -> None:
    def refuse(_config=None):
        raise AuthenticationException("Authentication failed.")

    monkeypatch.setattr(db_client, "DBWrapper", refuse)
    assert db_client.resolve_db_client() is None
    out = capsys.readouterr().out
    line = next(row for row in out.splitlines() if row.startswith("[warn]"))
    assert line.startswith("[warn] Couldn't use the database, so this run used Mealie's API instead:")
    assert "The SSH host refused the login (cookdex@mealie.lan)" in line
    assert "pw-Fallback-9" not in out

    log = tmp_path / "run.log"
    log.write_text(out)
    assert "refused the login" in grade_run(log, [])["warning_text"]  # listed under "Worth a look"

    problem = db_client.last_db_problem()
    assert problem and "refused the login" in problem["reason"] and problem["at"]


def test_settings_shows_the_last_problem_until_it_works_again(db_set_up: Path, tmp_path: Path, monkeypatch) -> None:
    db_client.record_db_problem("The SSH host refused the login (cookdex@mealie.lan).")
    app = make_app(tmp_path, monkeypatch, WEB_STATE_DB_PATH=str(db_set_up / "state.db"))[0]
    with TestClient(app) as client:
        login(client, *OWNER)
        shown = client.get(f"{BASE}/settings").json()["db_problem"]
        assert shown["reason"] == "The SSH host refused the login (cookdex@mealie.lan)."

        class Works:
            def __init__(self, _config=None):
                pass

        monkeypatch.setattr(db_client, "DBWrapper", Works)
        db_client.MealieDBClient()
        assert client.get(f"{BASE}/settings").json()["db_problem"] is None


def test_test_db_doesnt_record_a_job_problem(db_set_up: Path, monkeypatch) -> None:
    def refuse(_config=None):
        raise AuthenticationException("Authentication failed.")

    monkeypatch.setattr(db_client, "DBWrapper", refuse)
    with pytest.raises(AuthenticationException):
        db_client.MealieDBClient(record=False)
    assert db_client.last_db_problem() is None


def test_changing_a_database_setting_clears_the_old_reason(db_set_up: Path, tmp_path: Path, monkeypatch) -> None:
    """R5: the reason stayed until a later job happened to connect."""
    from tests.webapp import CSRF as _CSRF

    db_client.record_db_problem("The SSH host refused the login (cookdex@mealie.lan).")
    app = make_app(tmp_path, monkeypatch, WEB_STATE_DB_PATH=str(db_set_up / "state.db"))[0]
    with TestClient(app) as client:
        login(client, *OWNER)
        assert client.get(f"{BASE}/settings").json()["db_problem"]
        saved = client.put(f"{BASE}/settings", json={"env": {"MEALIE_DB_SSH_USER": "cookdex-tunnel"}}, headers=_CSRF)
        assert saved.status_code == 200
        assert saved.json()["db_problem"] is None
        assert db_client.last_db_problem() is None


def test_a_working_test_connection_clears_it(db_set_up: Path, monkeypatch) -> None:
    from cookdex.webui_server.routers import settings_api

    class Works:
        def __init__(self, _config=None, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        @property
        def _db(self):
            return type("Cursor", (), {"execute": lambda self, _sql: self, "fetchone": lambda self: (3,)})()

    db_client.record_db_problem("The database refused the login.")
    monkeypatch.setattr(db_client, "MealieDBClient", Works)
    ok, _detail = settings_api._test_db_connection({"MEALIE_DB_URL": "postgresql://mealie:pw@localhost:5432/mealie"})
    assert ok and db_client.last_db_problem() is None


def test_no_reason_is_shown_once_database_mode_is_off(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("MEALIE_DB_URL", raising=False)
    monkeypatch.setenv("WEB_STATE_DB_PATH", str(tmp_path / "data" / "state.db"))
    db_client.record_db_problem("The SSH host refused the login.")
    app = make_app(tmp_path, monkeypatch, WEB_STATE_DB_PATH=str(tmp_path / "data" / "state.db"), MEALIE_DB_URL=None)[0]
    with TestClient(app) as client:
        login(client, *OWNER)
        assert client.get(f"{BASE}/settings").json()["db_problem"] is None
