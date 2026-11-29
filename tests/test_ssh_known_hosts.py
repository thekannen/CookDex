"""Trusted SSH host keys are kept next to state.db, so a recreated container remembers them.

paramiko comes with the optional ``db`` extra, which CI doesn't install, so it
is imported inside the tests that need it.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from cookdex import db_client
from cookdex.webui_server import db_detect


def _set_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """expanduser reads HOME on POSIX and USERPROFILE on Windows."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
def data_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The image's setup: the app user has no home folder, state.db lives in a mounted folder."""
    _set_home(monkeypatch, tmp_path / "nonexistent")
    folder = tmp_path / "cache" / "webui"
    monkeypatch.setenv("WEB_STATE_DB_PATH", str(folder / "state.db"))
    return folder


def test_keys_are_kept_next_to_state_db_when_there_is_no_home(data_folder: Path) -> None:
    assert db_client._known_hosts_path() == str(data_folder / "known_hosts")
    assert db_client._personal_known_hosts() == ""


def _key():
    paramiko = pytest.importorskip("paramiko")
    return paramiko.RSAKey.generate(1024)


def test_first_connect_records_the_key_owner_only(data_folder: Path) -> None:
    key = _key()
    assert db_client.check_or_trust_host_key("mealie.lan", key) is False
    path = data_folder / "known_hosts"
    if os.name == "posix":  # Windows has no mode bits
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert db_client.check_or_trust_host_key("mealie.lan", key) is True
    assert db_client._stored_host_keys("mealie.lan")[key.get_name()] == key


def test_a_changed_key_is_refused_after_a_restart(data_folder: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Detect's trust-on-first-use, driven through _ssh_exec with a fake SSH client."""
    paramiko = pytest.importorskip("paramiko")
    first, other = paramiko.RSAKey.generate(1024), paramiko.RSAKey.generate(1024)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "cookdex_mealie").write_text("not used")
    _set_home(monkeypatch, home)
    presented = {"key": first}

    class Channel:
        def recv_exit_status(self):
            return 0

    class Stream:
        channel = Channel()

        def read(self):
            return b"ok"

    class FakeClient:
        def set_missing_host_key_policy(self, policy):
            self.policy = policy

        def connect(self, hostname, **_kwargs):
            self.policy.missing_host_key(self, hostname, presented["key"])

        def exec_command(self, command, timeout=None):
            return None, Stream(), Stream()

        def close(self):
            pass

    monkeypatch.setattr(paramiko, "SSHClient", FakeClient)
    assert db_detect._ssh_exec("mealie.lan", "cookdex", "cookdex_mealie", "true")[2] == 0
    assert (data_folder / "known_hosts").is_file()

    # A restart: nothing is held in memory, only the file in the data folder is left.
    presented["key"] = other
    with pytest.raises(db_client.HostKeyChangedError):
        db_detect._ssh_exec("mealie.lan", "cookdex", "cookdex_mealie", "true")
    assert db_client._stored_host_keys("mealie.lan")[first.get_name()] == first


def test_keys_you_already_trust_in_ssh_are_honoured_but_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paramiko = pytest.importorskip("paramiko")
    key, other = paramiko.RSAKey.generate(1024), paramiko.RSAKey.generate(1024)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    personal = paramiko.HostKeys()
    personal.add("mealie.lan", key.get_name(), key)
    personal.save(str(home / ".ssh" / "known_hosts"))
    before = (home / ".ssh" / "known_hosts").read_text()
    _set_home(monkeypatch, home)
    monkeypatch.setenv("WEB_STATE_DB_PATH", str(tmp_path / "data" / "state.db"))

    assert db_client.check_or_trust_host_key("mealie.lan", key) is True
    with pytest.raises(db_client.HostKeyChangedError, match="has changed"):
        db_client.check_or_trust_host_key("mealie.lan", other)
    assert db_client.check_or_trust_host_key("other.lan", other) is False
    assert (home / ".ssh" / "known_hosts").read_text() == before
