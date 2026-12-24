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
        (PermissionError(13, "Permission denied"), "can't read the SSH key file"),
        (_named("PasswordRequiredException")("Private key file is encrypted"), "can't be used"),
        (_named("AuthenticationException")("Authentication failed."), "refused the login"),
        (_named("NoValidConnectionsError")("Unable to connect to port 22"), "Couldn't reach the SSH host"),
        (_named("SSHException")("Error reading SSH protocol banner"), "wait a minute"),
        (_named("SSHForwardingRefusedError")("no"), "AllowTcpForwarding yes"),
        (_named("DatabasePortClosedError")("no"), "nothing answered at the database"),
        (socket.gaierror(8, "nodename nor servname provided"), "Couldn't reach"),
        (_named("BaseSSHTunnelForwarderError")("Could not establish session to SSH gateway"), "Detect says which"),
    ],
)
def test_ssh_refusals_are_explained(exc: BaseException, expected: str) -> None:
    reason = describe_connection_error(exc, ssh="cookdex@mealie.lan")
    assert expected in reason
    assert "cookdex@mealie.lan" in reason or "Detect" in reason or "The SSH login worked" in reason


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
        def __init__(self, _config, **_kwargs):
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


def _fake_paramiko_failing(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    """paramiko's SSHClient whose connect fails with *error*, without importing paramiko."""
    import sys
    import types

    class Client:
        def set_missing_host_key_policy(self, _policy):
            pass

        def connect(self, **_kwargs):
            raise error

        def close(self):
            pass

    fake = types.SimpleNamespace(SSHClient=Client, MissingHostKeyPolicy=object, PKey=object)
    monkeypatch.setitem(sys.modules, "paramiko", fake)


def _set_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """expanduser reads HOME on POSIX and USERPROFILE on Windows."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def _key_on_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "cookdex_mealie").write_text("PRIVATE KEY")
    _set_home(monkeypatch, home)


@pytest.mark.parametrize("fallback", ["no-ssh-binary", "ssh-exit-255"])
def test_detect_keeps_paramikos_reason_when_the_ssh_binary_cant_help(tmp_path, monkeypatch, fallback) -> None:
    """R5: in the image there is no ssh, and a refused login read 'key not found or path not allowed'."""
    _key_on_disk(tmp_path, monkeypatch)
    _fake_paramiko_failing(monkeypatch, _named("AuthenticationException")("Authentication failed."))

    def ssh_binary(*_args, **_kwargs):
        if fallback == "no-ssh-binary":
            raise FileNotFoundError("ssh")
        return "", "Permission denied (publickey).", 255

    monkeypatch.setattr(db_detect, "_subprocess_ssh", ssh_binary)
    ok, detail, _found = db_detect._detect_db_credentials("mealie.lan", "cookdex", "cookdex_mealie")
    assert not ok
    assert detail.startswith("The SSH host refused the login (cookdex@mealie.lan)")


def test_detect_still_says_when_the_key_isnt_there(tmp_path, monkeypatch) -> None:
    _set_home(monkeypatch, tmp_path / "nobody")
    monkeypatch.setattr(db_detect, "SSH_KEY_DIRS", ())
    ok, detail, _found = db_detect._detect_db_credentials("mealie.lan", "cookdex", "cookdex_mealie")
    assert not ok and "key not found or path not allowed" in detail


def test_detect_saves_nothing_for_a_sqlite_mealie(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R5: with DB_ENGINE=sqlite Detect saved sqlite:////app/data/mealie.db over the stored string."""
    from fastapi.testclient import TestClient

    from tests.webapp import BASE, OWNER, make_app
    from tests.webapp import CSRF as _CSRF
    from tests.webapp import login_as as login

    monkeypatch.setattr(settings_api, "_detect_db_credentials",
                        lambda *_a: (True, "Detected sqlite credentials.", {"MEALIE_DB_TYPE": "sqlite"}))
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login(client, *OWNER)
        body = client.post(f"{BASE}/settings/detect/db", json={"ssh_host": "mealie.lan"}, headers=_CSRF).json()
    assert body["ok"] is False and "SQLite" in body["detail"] and "Nothing was saved" in body["detail"]
    assert "MEALIE_DB_URL" not in app.state.services.state.list_encrypted_secrets()


@pytest.mark.skipif(not Path("/dev/shm").is_dir(), reason="no /dev/shm here")
def test_the_ssh_binarys_key_copy_is_made_in_memory(tmp_path: Path) -> None:
    key = tmp_path / "cookdex_mealie"
    key.write_text("PRIVATE KEY")
    key.chmod(0o644)
    with db_detect._key_ssh_accepts(str(key)) as used:
        assert used.startswith("/dev/shm/")


def test_the_ssh_catch_all_names_only_the_error_type() -> None:
    """An unrecognised SSH error may quote a URL or key text; none of it is repeated."""
    leaky = _named("SomethingOdd")(f"while sending {URL} with AAAAC3NzaC1lZDI1NTE5AAAAIKey")
    reason = describe_connection_error(leaky, ssh="cookdex@mealie.lan")
    assert reason == "The SSH connection failed (cookdex@mealie.lan) (SomethingOdd)."


@pytest.mark.parametrize(("user", "explained"), [("cookdex-tunnel", True), ("root", False)])
def test_detect_says_when_the_user_may_lack_access(monkeypatch: pytest.MonkeyPatch, user: str, explained: bool) -> None:
    """#240: the setup script's tunnel-only user logs in fine but can't read Mealie's settings."""
    monkeypatch.setattr(db_detect, "_ssh_exec", lambda *_args, **_kwargs: ("", "permission denied", 1))
    ok, detail, detected = db_detect._detect_db_credentials("mealie.lan", user, "key")
    assert not ok and detected == {}
    assert ("type the connection string in yourself" in detail) is explained
