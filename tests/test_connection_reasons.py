"""Test DB and Detect say why a connection was refused, without secrets (UAT 2026-11-29)."""
from __future__ import annotations

import socket
from pathlib import Path

import pytest

from cookdex import db_client
from cookdex.db_client import DBConfig, HostKeyChangedError, describe_connection_error
from cookdex.webui_server import db_detect
from cookdex.webui_server.routers import settings_api

PASSWORD = "pw-Reason-41"
URL = f"postgresql://mealie:{PASSWORD}@db.lan:5432/mealie"


def _named(name: str, base: type[BaseException] = Exception) -> type[BaseException]:
    """An exception class named like paramiko's, without importing paramiko."""
    return type(name, (base,), {})


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (HostKeyChangedError("Host key for 'mealie.lan' has changed."), "key changed since CookDex first trusted it"),
        (_named("BadHostKeyException")("Host key for server mealie.lan does not match"), "key changed"),
        (RuntimeError("CookDex hasn't seen mealie.lan's SSH host key yet, so ... use Detect once"), "use Detect once"),
        (PermissionError(13, "Permission denied"), "can't read the SSH key file"),
        (_named("PasswordRequiredException")("Private key file is encrypted"), "can't be used"),
        (_named("AuthenticationException")("Authentication failed."), "refused the login"),
        (_named("NoValidConnectionsError")("Unable to connect to port 22"), "Couldn't reach the SSH host"),
        (socket.gaierror(8, "nodename nor servname provided"), "Couldn't reach"),
        (_named("BaseSSHTunnelForwarderError")("Could not establish session to SSH gateway"), "Detect says which"),
    ],
)
def test_ssh_refusals_are_explained(exc: BaseException, expected: str) -> None:
    reason = describe_connection_error(exc, ssh="cookdex@mealie.lan")
    assert expected in reason
    assert "cookdex@mealie.lan" in reason or "Detect" in reason


def test_database_refusals_are_explained_without_the_url() -> None:
    operational = _named("OperationalError")
    refused = operational(f'connection to server at "db.lan", port 5432 failed: FATAL:  password authentication failed for user "mealie" {URL}')
    reason = describe_connection_error(refused, database="mealie@db.lan:5432/mealie")
    assert reason == "The database refused the login for mealie@db.lan:5432/mealie. Check the user and password."
    down = operational('connection to server at "db.lan" (10.0.0.5), port 5432 failed: Connection refused')
    assert "Couldn't reach mealie@db.lan:5432/mealie" in describe_connection_error(down, database="mealie@db.lan:5432/mealie")
    other = describe_connection_error(operational(f"weird {URL}"), database="mealie@db.lan:5432/mealie")
    assert PASSWORD not in other and "postgresql://" not in other


def test_test_db_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    class Refusing:
        def __init__(self, _config):
            pass

        def __enter__(self):
            raise _named("OperationalError")(f"FATAL: password authentication failed for user \"mealie\" {URL}")

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(db_client, "MealieDBClient", Refusing)
    monkeypatch.setattr(db_client, "db_config", lambda _env: DBConfig(kind="postgres", host="db.lan", port=5432,
                                                                       user="mealie", password=PASSWORD))
    ok, detail = settings_api._test_db_connection({})
    assert not ok
    assert detail.startswith("The database refused the login")
    assert PASSWORD not in detail


def test_detect_says_the_host_key_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def changed(*_args, **_kwargs):
        raise HostKeyChangedError("Host key for 'mealie.lan' has changed.")

    monkeypatch.setattr(db_detect, "_ssh_exec", changed)
    with pytest.raises(HostKeyChangedError):
        db_detect._detect_db_credentials("mealie.lan", "cookdex", "cookdex_mealie")

    def unreachable(*_args, **_kwargs):
        raise _named("NoValidConnectionsError")("Unable to connect to port 22 on 10.0.0.9")

    monkeypatch.setattr(db_detect, "_ssh_exec", unreachable)
    ok, detail, _found = db_detect._detect_db_credentials("mealie.lan", "cookdex", "cookdex_mealie")
    assert not ok and detail.startswith("Couldn't reach the SSH host (cookdex@mealie.lan)")


def test_the_detect_route_passes_the_host_key_reason_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from tests.webapp import BASE, OWNER, make_app
    from tests.webapp import CSRF as _CSRF
    from tests.webapp import login_as as login

    def changed(*_args, **_kwargs):
        raise HostKeyChangedError("Host key for 'mealie.lan' has changed.")

    monkeypatch.setattr(db_detect, "_ssh_exec", changed)
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login(client, *OWNER)
        body = client.post(f"{BASE}/settings/detect/db", json={"ssh_host": "mealie.lan"}, headers=_CSRF).json()
    assert body["ok"] is False
    assert "key changed since CookDex first trusted it" in body["detail"]
